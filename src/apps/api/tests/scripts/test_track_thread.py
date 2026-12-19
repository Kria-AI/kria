"""Read-only thread tracker for phone verification runs (scripts/kria/track_thread.py, KRI-1802).

The tracker is what a verification row in Linear is written from, so a wrong answer becomes
a wrong result on a ticket. Failure catalogue, written before the script:

- it stops after the first page (the admin events read returns 100 per page), so a long chat
  looks like "the message never arrived" (happened during KRI-1802);
- it follows ``next_cursor`` wrongly: repeats or skips events between pages, or loops forever
  when the cursor does not move;
- it prints when it polled instead of the event's own ``created_at`` (poll times were up to
  40 s late during KRI-1802);
- it reports the wrong installed build: only the first message's build when the phone was
  updated mid-chat, or a build for a message that carries none (old client) instead of unknown;
- it says the create card is open after the card was approved, denied, cancelled, closed by
  an error, or after it expired; or says no card when the newest request has no decision yet;
- with several cards in one chat it judges an older one instead of the newest;
- follow mode prints an event twice or misses one that arrived between polls;
- it sends anything but GET, or prints the admin token (covered by building on scripts/admin.py
  and reading only through one GET helper).

Its output lands in agent transcripts and Linear rows, so by default it must show metadata only
(ids, times, states, counts), never what the creator or Kria wrote. Failure catalogue for that,
written before the change (review hold on #2804):

- a default line prints the message or reply text;
- default ``--json`` dumps ``content`` or the raw ``payload`` (plan blocks, titles, prompts);
- a payload field nobody listed as metadata reaches the default output because the filter
  removes known text fields instead of keeping known metadata fields;
- ``--follow`` prints new events through a path that skips the default;
- the opt-in flag does not bring the text back, so a reviewer who needs it cannot get it.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[5]
_SPEC = importlib.util.spec_from_file_location(
    "track_thread", _REPO_ROOT / "scripts" / "kria" / "track_thread.py"
)
assert _SPEC is not None
assert _SPEC.loader is not None
track = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = track  # dataclasses look the module up while it loads
_SPEC.loader.exec_module(track)

T0 = datetime(2026, 12, 18, 15, 0, 0, tzinfo=UTC)


def _event(seq: int, kind: str, *, at: datetime | None = None, payload=None, content=None):
    return {
        "id": f"e{seq}",
        "sequence": seq,
        "kind": kind,
        "actor": "user" if kind == "user_message" else "system",
        "revision": seq,
        "created_at": (at or T0 + timedelta(seconds=seq)).isoformat(),
        "content": content,
        "payload": payload,
    }


def _user(seq: int, build: str | None, *, at: datetime | None = None):
    link = {"client_build": build, "client_version": "0.1.0"} if build else None
    payload = {"turn_status": "pending"}
    if link is not None:
        payload["request_outcome_link"] = link
    return _event(seq, "user_message", at=at, payload=payload, content="hi")


class _PagedServer:
    """Serves a list of events the way the admin route does: ``sequence > cursor``, limit+1."""

    def __init__(self, events, *, stuck_cursor: bool = False):
        self.events = events
        self.calls: list[dict] = []
        self.stuck_cursor = stuck_cursor

    def __call__(self, path: str, query: dict[str, str]) -> dict:
        self.calls.append(dict(query))
        after = int(query.get("cursor", "-1"))
        limit = int(query["limit"])
        rest = [e for e in self.events if e["sequence"] > after]
        page = rest[:limit]
        has_more = len(rest) > limit
        cursor = None
        if has_more and page:
            cursor = str(after if self.stuck_cursor and after >= 0 else page[-1]["sequence"])
        return {"thread_id": "t", "runtime_version": 2, "events": page, "next_cursor": cursor}


def test_reads_every_page_to_the_end_without_repeats():
    events = [_event(i, "plan_block") for i in range(250)]
    server = _PagedServer(events)

    got, pages = track.read_all_events(server, "t", page_size=100)

    assert [e["sequence"] for e in got] == list(range(250))
    assert pages == 3
    assert [c.get("cursor") for c in server.calls] == [None, "99", "199"]


def test_resumes_after_a_known_sequence_for_follow_mode():
    events = [_event(i, "plan_block") for i in range(12)]
    got, _ = track.read_all_events(_PagedServer(events), "t", page_size=5, after_sequence=6)

    assert [e["sequence"] for e in got] == [7, 8, 9, 10, 11]


def test_a_cursor_that_does_not_move_stops_with_an_error():
    events = [_event(i, "plan_block") for i in range(30)]
    with pytest.raises(track.TrackerError):
        track.read_all_events(_PagedServer(events, stuck_cursor=True), "t", page_size=10)


def test_installed_builds_keep_every_build_in_order_and_mark_unknown():
    events = [
        _user(1, None),
        _user(3, "2236"),
        _user(5, "2236"),
        _user(9, "2240"),
    ]

    builds = track.installed_builds(events)

    assert [(b.build, b.first_sequence, b.messages) for b in builds] == [
        ("unknown", 1, 1),
        ("2236", 3, 2),
        ("2240", 9, 1),
    ]


def test_a_card_tap_is_not_a_message_from_an_unknown_build():
    """Seen on d4b205f9: confirming the clip-order card writes an inert user_message with no
    request_outcome_link. It is a tap, not a message from an old app."""
    tap = _event(16, "user_message", payload={"inert": True, "turn_status": "completed"})
    events = [_user(9, "2240"), tap, _user(18, "2240")]

    builds = track.installed_builds(events)

    assert [(b.build, b.messages) for b in builds] == [("2240", 2)]
    assert "build" not in track.event_lines([tap], local_tz=UTC)[0]


def _requested(seq: int, approval_id: str, *, expires: datetime):
    return _event(
        seq,
        "approval_requested",
        payload={"approval_id": approval_id, "expires_at": expires.isoformat()},
    )


@pytest.mark.parametrize(
    ("closing_kind", "state"),
    [
        ("approval_approved", "approved"),
        ("approval_denied", "denied"),
        ("approval_cancelled", "cancelled"),
        ("assistant_error", "closed"),
    ],
)
def test_a_decided_card_is_not_open(closing_kind, state):
    later = T0 + timedelta(hours=1)
    events = [
        _requested(1, "a1", expires=later),
        _event(2, closing_kind, payload={"approval_id": "a1"}),
    ]

    card = track.approval_state(events, now=T0 + timedelta(minutes=1))

    assert card.open is False
    assert card.state == state
    assert card.approval_id == "a1"
    assert card.closed_sequence == 2


def test_an_undecided_card_is_open_until_it_expires():
    expires = T0 + timedelta(minutes=30)
    events = [_requested(1, "a1", expires=expires), _event(2, "plan_block", payload={})]

    assert track.approval_state(events, now=T0 + timedelta(minutes=5)).open is True
    expired = track.approval_state(events, now=expires + timedelta(seconds=1))
    assert expired.open is False
    assert expired.state == "expired"


def test_the_newest_card_decides_not_an_older_one():
    later = T0 + timedelta(hours=1)
    events = [
        _requested(1, "old", expires=later),
        _event(2, "approval_approved", payload={"approval_id": "old"}),
        _event(3, "render_queued", payload={"approval_id": "old", "job_id": "j1"}),
        _requested(4, "new", expires=later),
    ]

    card = track.approval_state(events, now=T0)

    assert card.open is True
    assert card.approval_id == "new"


def test_order_card_dead_end_reads_as_no_open_card():
    """KRI-1862 shape: the card is denied by the order confirm and nothing new is offered."""
    later = T0 + timedelta(hours=1)
    events = [
        _requested(14, "dc82", expires=later),
        _event(15, "approval_denied", payload={"approval_id": "dc82", "render_dispatched": False}),
        _user(16, None),
        _event(17, "clip_order_card", payload={}),
    ]

    card = track.approval_state(events, now=T0)

    assert card.open is False
    assert card.state == "denied"


def test_no_card_ever_offered():
    card = track.approval_state([_user(1, "2240")], now=T0)
    assert card.open is False
    assert card.state == "none"
    assert card.approval_id is None


def test_event_line_uses_the_events_own_time_and_time_since_the_message():
    message_at = T0
    reply_at = T0 + timedelta(seconds=25, milliseconds=300)
    events = [
        _user(1, "2240", at=message_at),
        _event(2, "draft_applied", at=reply_at, payload={}, content="Yapıldı"),
    ]

    lines = track.event_lines(events, local_tz=UTC)

    assert "15:00:25.300Z" in lines[1]
    assert "+25.3s" in lines[1]
    assert "build 2240" in lines[0]


_THREAD = "d4b205f9-0000-4000-8000-000000000001"
_SECRET_PROMPT = "Kutsal Vadi gezimin montajını yap"
_SECRET_REPLY = "Başlığı büyüttüm"
_SECRET_FIELD = "gizli başlık metni"


def _private_chat():
    """A chat whose text lives in content and in payload fields, metadata or not."""
    later = T0 + timedelta(hours=1)
    message = _user(1, "2242")
    message["content"] = _SECRET_PROMPT
    message["payload"]["text"] = _SECRET_PROMPT
    return [
        message,
        _event(2, "plan_block", payload={"title": _SECRET_FIELD, "summary": _SECRET_FIELD}),
        _event(
            3,
            "approval_requested",
            payload={"approval_id": "a1", "expires_at": later.isoformat(), "note": _SECRET_FIELD},
        ),
        _event(4, "assistant_message", payload={"headline": _SECRET_FIELD}, content=_SECRET_REPLY),
    ]


def _run(monkeypatch, capsys, argv, events, *, arrives_while_following=()):
    server = _PagedServer(list(events))
    monkeypatch.setattr(track, "make_fetch", lambda **_: server)
    sleeps = {"n": 0}

    def _sleep(_seconds):
        sleeps["n"] += 1
        if sleeps["n"] == 1:
            server.events.extend(arrives_while_following)
            return
        raise KeyboardInterrupt

    monkeypatch.setattr(track.time, "sleep", _sleep)
    assert track.main([_THREAD, *argv]) == 0
    return capsys.readouterr().out


def _new_reply():
    return _event(
        5, "assistant_message", payload={"headline": _SECRET_FIELD}, content=_SECRET_REPLY
    )


@pytest.mark.parametrize("argv", [[], ["--json"], ["--follow"]], ids=["lines", "json", "follow"])
def test_default_output_is_metadata_only(monkeypatch, capsys, argv):
    out = _run(monkeypatch, capsys, argv, _private_chat(), arrives_while_following=[_new_reply()])

    for secret in (_SECRET_PROMPT, _SECRET_REPLY, _SECRET_FIELD):
        assert secret not in out
    # The metadata a verification row is written from is still there.
    for kept in ("2242", "a1", "approval_requested", "assistant_message"):
        assert kept in out
    if argv == ["--follow"]:
        assert "#5" in out


@pytest.mark.parametrize("argv", [[], ["--json"], ["--follow"]], ids=["lines", "json", "follow"])
def test_text_only_with_the_explicit_opt_in(monkeypatch, capsys, argv):
    out = _run(
        monkeypatch,
        capsys,
        ["--include-content", *argv],
        _private_chat(),
        arrives_while_following=[_new_reply()],
    )

    assert _SECRET_PROMPT in out
    assert _SECRET_REPLY in out
    if argv == ["--json"]:
        assert _SECRET_FIELD in out
