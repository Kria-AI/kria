"""Runtime lock-order recorder (KRI-1865 T5).

The static guard (``tests/routes/test_lock_order.py``) reads source: it cannot see an implicit
``UPDATE users`` at commit, a lock taken in another module, or the media lock the migration-0103
trigger takes. This plugin watches every statement a Postgres-backed test runs. When app code
locks or writes the creator's ``users`` row after a post-level row in the same transaction, the
test fails and names the app function. ``app.db_locks`` puts the creator first.

Ways this could fail, written before the code:

R1  A path locks or writes ``users`` after a post row in one transaction: must fail the test,
    unless it locked her row before the first post row (a later write re-uses that lock).
R2  A commit, rollback or pool check-in ends the transaction: must forget its locks, or a later
    transaction on the same connection is blamed.
R3  Two connections (two requests at once): each has its own record.
R4  A plain read, or a ``FOR KEY SHARE``/``FOR SHARE`` read (foreign-key style), is no lock here.
R5  Test code (fixtures, raw setup SQL) is not app code: only an app frame is blamed, and only
    an app frame's post lock opens the window. A test that inserts a thread and then calls a
    service in the same transaction is not an order the app runs (found in CI on #2855:
    tests/services/test_creator_direction_postgres.py).
R6  Async routes run SQL in a greenlet whose own stack holds no app frame: the blamed frame is
    found through the parent greenlet.
R7  The debt list silences only the functions it names, each with a reason.

Set ``LOCK_ORDER_RECORDER=report`` to print every finding instead of failing.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import greenlet
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import Pool

APP_ROOT = str(Path(__file__).resolve().parents[1] / "app") + os.sep
_SKIPPED = (APP_ROOT + "database.py", APP_ROOT + "db_locks.py")
_POST_TABLES = (
    r"(?:plan_items|content_plans|jobs|creation_threads|generated_media_operations|personas)"
)
_FOR_WRITE = r"\bfor\s+(?:no\s+key\s+)?update\b"
_USERS = re.compile(
    rf"^\s*(?:select\b.*\bfrom\s+users\b.*{_FOR_WRITE}|update\s+users\b|delete\s+from\s+users\b)",
    re.IGNORECASE | re.DOTALL,
)
_POST = re.compile(
    rf"^\s*(?:select\b.*\bfrom\s+{_POST_TABLES}\b.*{_FOR_WRITE}"
    rf"|(?:update|delete\s+from|insert\s+into)\s+{_POST_TABLES}\b)",
    re.IGNORECASE | re.DOTALL,
)
_KEY = "kri1865_post_lock"
_CREATOR_FIRST = "kri1865_creator_first"

#: App functions that still lock or write the creator after a post row, each with its reason.
#: Delete an entry once its path is fixed.
KNOWN_LATE_CREATOR: dict[str, str] = {
    "services/creator_comparison_persistence.py::verify_saved_candidate": (
        "Scratch-database CLI (require_scratch_database) deleting the throwaway account it made; "
        "never runs where another request can hold her rows."
    ),
    "services/finished_style_learning.py::stage_prepared_style_edit": (
        "Only a test calls it outside a route (test_finished_style_learning). Its production "
        "callers lock the creator first: editor Save and creator craft (lock_creator), the chat "
        "copilot edit (message_thread)."
    ),
}

_found: list[tuple[str, str, str]] = []


def _frames():
    frame = sys._getframe(2)
    while frame is not None:
        yield frame
        frame = frame.f_back
    parent = greenlet.getcurrent().parent
    while parent is not None:
        frame = parent.gr_frame
        while frame is not None:
            yield frame
            frame = frame.f_back
        parent = parent.parent


def _app_frame() -> str | None:
    """The entry point (outermost app frame), and where the statement ran (innermost)."""
    names = [
        f"{frame.f_code.co_filename[len(APP_ROOT) :]}::{frame.f_code.co_name}"
        for frame in _frames()
        if frame.f_code.co_filename.startswith(APP_ROOT)
        and not frame.f_code.co_filename.startswith(_SKIPPED)
    ]
    if not names:
        return None
    return names[-1] if len(names) == 1 else f"{names[-1]} (via {names[0]})"


def _before_execute(conn, _cursor, statement, *_rest) -> None:
    if _USERS.match(statement):
        post = conn.info.get(_KEY)
        if post is None:
            conn.info[_CREATOR_FIRST] = True  # later writes of her row re-use this lock
        elif not conn.info.get(_CREATOR_FIRST):
            blamed = _app_frame()
            if blamed is not None:
                _found.append((blamed, post, " ".join(statement.split())[:160]))
    elif _POST.match(statement) and _KEY not in conn.info:
        where = _app_frame()
        if where is not None:  # R5: a test's own setup rows open no window
            conn.info[_KEY] = f"{where}: {' '.join(statement.split())[:120]}"


def _forget(conn, *_rest) -> None:
    conn.info.pop(_KEY, None)
    conn.info.pop(_CREATOR_FIRST, None)


def _forget_record(_dbapi_connection, record, *_rest) -> None:
    record.info.pop(_KEY, None)
    record.info.pop(_CREATOR_FIRST, None)


def pytest_configure(config) -> None:  # noqa: ARG001
    event.listen(Engine, "before_cursor_execute", _before_execute)
    event.listen(Engine, "commit", _forget)
    event.listen(Engine, "rollback", _forget)
    event.listen(Pool, "checkin", _forget_record)


def _entry(blamed: str) -> str:
    return blamed.split(" (via ", 1)[0]


@pytest.fixture(autouse=True)
def _creator_locked_first(request):
    _found.clear()
    yield
    late = sorted({f for f in _found if _entry(f[0]) not in KNOWN_LATE_CREATOR})
    _found.clear()
    if not late:
        return
    lines = [
        f"{blamed} locks or writes users after a post row ({post}): {sql}"
        for blamed, post, sql in late
    ]
    if os.environ.get("LOCK_ORDER_RECORDER") == "report":
        prefix = f"\nLOCK_ORDER_RECORDER {request.node.nodeid} :: "
        print(prefix + prefix.join(lines))
        return
    pytest.fail(
        "creator locked after a post row in one transaction (deadlock risk; app.db_locks puts "
        "the creator first, KRI-1865):\n" + "\n".join(lines),
        pytrace=False,
    )
