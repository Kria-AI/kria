#!/usr/bin/env python3
"""Read-only tracker for one Kria chat during a phone verification run (KRI-1802).

Reads ``GET /admin/creation-threads/<id>/events`` through the same token handling as
``scripts/admin.py`` and prints, for every event:

* the event's own ``created_at`` (UTC and the Mac's local time), never the time it was polled;
* how long after the creator's last message it happened (``+25.3s``);
* for a creator message, the installed app build from ``request_outcome_link.client_build``;
* job ids for renders, approval ids for create cards.

By default it prints metadata only (ids, times, states, counts): no message or reply text and
no raw payload, because its output ends up in agent transcripts and ticket rows. A message
shows as ``(42 chars)``. ``--include-content`` adds the text (and the full events with
``--json``); use it only when the text itself is the evidence.

It follows ``next_cursor`` to the last page (the route returns 100 events per page, so a
long chat otherwise looks like "the message never arrived"). The footer says which builds
sent messages in this chat and whether a create card ("Bu videoyu oluştur") is open now.

``--follow`` keeps polling and prints only new events, one line each, plus a line whenever
the create card opens or closes. It only ever sends GET.

    python3 scripts/kria/track_thread.py <thread-id>                 # prod, whole chat
    python3 scripts/kria/track_thread.py <thread-id> --follow        # live, Ctrl-C to stop
    python3 scripts/kria/track_thread.py <thread-id> --local         # local API
    python3 scripts/kria/track_thread.py <thread-id> --include-content  # also the text

Stdlib only, like scripts/admin.py. Exits 1 when the server cannot be read.
"""

from __future__ import annotations

import argparse
import http.client
import importlib.util
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any

_ADMIN_PATH = Path(__file__).resolve().parent.parent / "admin.py"
_spec = importlib.util.spec_from_file_location("kria_admin_cli", _ADMIN_PATH)
assert _spec is not None and _spec.loader is not None
admin_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(admin_cli)

Fetch = Callable[[str, dict[str, str]], dict[str, Any]]

# An approval_requested card is closed by any of these carrying its approval_id.
# assistant_error is how runtime._close_pending_approval closes a card it can no longer decide.
_CLOSING_KINDS = {
    "approval_approved": "approved",
    "approval_denied": "denied",
    "approval_cancelled": "cancelled",
    "approval_expired": "expired",
    "assistant_error": "closed",
}


# The only event fields the default output shows. Everything else (content, payload) can hold
# what the creator or Kria wrote, so the default keeps known metadata instead of dropping
# known text: a new payload field stays hidden until someone lists it here.
_EVENT_METADATA_KEYS = (
    "id",
    "sequence",
    "kind",
    "actor",
    "revision",
    "created_at",
    "client_event_id",
    "turn_id",
    "brief_version",
)


class TrackerError(RuntimeError):
    pass


def read_all_events(
    fetch: Fetch,
    thread_id: str,
    *,
    page_size: int = 100,
    after_sequence: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Every event after ``after_sequence`` (all when None), following next_cursor to the end."""
    path = f"/admin/creation-threads/{thread_id}/events"
    events: list[dict[str, Any]] = []
    cursor = None if after_sequence is None else str(after_sequence)
    pages = 0
    while True:
        query = {"limit": str(page_size)}
        if cursor is not None:
            query["cursor"] = cursor
        body = fetch(path, query)
        pages += 1
        events.extend(body.get("events") or [])
        next_cursor = body.get("next_cursor")
        if next_cursor is None:
            return events, pages
        if cursor is not None and int(next_cursor) <= int(cursor):
            raise TrackerError(f"next_cursor did not move past {cursor} (got {next_cursor})")
        cursor = str(next_cursor)


@dataclass(frozen=True)
class Build:
    build: str
    first_sequence: int
    first_at: str | None
    messages: int


def _client_build(event: dict[str, Any]) -> str:
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    link = payload.get("request_outcome_link")
    build = link.get("client_build") if isinstance(link, dict) else None
    return str(build) if build else "unknown"


def _is_tap(event: dict[str, Any]) -> bool:
    """A card tap (e.g. confirming the clip order) is stored as an inert user_message."""
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    return bool(payload.get("inert"))


def installed_builds(events: list[dict[str, Any]]) -> list[Build]:
    """Builds that sent creator messages, in the order they first appear."""
    order: list[str] = []
    first: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    for event in events:
        if event.get("kind") != "user_message" or _is_tap(event):
            continue
        build = _client_build(event)
        if build not in first:
            order.append(build)
            first[build] = event
        counts[build] = counts.get(build, 0) + 1
    return [
        Build(b, int(first[b]["sequence"]), first[b].get("created_at"), counts[b]) for b in order
    ]


@dataclass(frozen=True)
class CardState:
    state: str  # none | open | expired | approved | denied | cancelled | closed
    approval_id: str | None = None
    requested_sequence: int | None = None
    requested_at: str | None = None
    expires_at: str | None = None
    closed_sequence: int | None = None
    closed_at: str | None = None

    @property
    def open(self) -> bool:
        return self.state == "open"


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def approval_state(events: list[dict[str, Any]], *, now: datetime) -> CardState:
    """Whether the newest create card in the chat is still waiting for the creator's tap."""
    requested = None
    for event in events:
        if event.get("kind") == "approval_requested":
            requested = event
    if requested is None:
        return CardState("none")
    payload = requested.get("payload") or {}
    approval_id = payload.get("approval_id")
    base = {
        "approval_id": approval_id,
        "requested_sequence": int(requested["sequence"]),
        "requested_at": requested.get("created_at"),
        "expires_at": payload.get("expires_at"),
    }
    for event in events:
        if int(event["sequence"]) <= int(requested["sequence"]):
            continue
        kind = event.get("kind")
        later = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if kind in _CLOSING_KINDS and later.get("approval_id") == approval_id:
            return CardState(
                _CLOSING_KINDS[kind],
                closed_sequence=int(event["sequence"]),
                closed_at=event.get("created_at"),
                **base,
            )
    expires_at = _parse_time(payload.get("expires_at"))
    if expires_at is not None and now >= expires_at:
        return CardState("expired", **base)
    return CardState("open", **base)


def _clock(value: str | None, local_tz: tzinfo | None) -> str:
    moment = _parse_time(value)
    if moment is None:
        return "?"
    utc = moment.astimezone(UTC)
    text = utc.strftime("%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"
    local = moment.astimezone(local_tz)
    if local.utcoffset() != utc.utcoffset():
        text += f" ({local.strftime('%H:%M:%S')} local)"
    return text


_JOB_KINDS = frozenset({"render_queued", "generation_ready", "render_cancelled"})


def _detail(event: dict[str, Any]) -> str:
    kind = event.get("kind")
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    bits: list[str] = []
    if kind == "user_message":
        bits.append("card tap" if _is_tap(event) else f"build {_client_build(event)}")
        if payload.get("turn_status"):
            bits.append(f"turn {payload['turn_status']}")
    if kind == "approval_requested":
        bits.append(f"card {payload.get('approval_id')} expires {payload.get('expires_at')}")
    elif payload.get("approval_id") and kind in _CLOSING_KINDS:
        bits.append(f"card {payload.get('approval_id')}")
    if payload.get("job_id") and kind in _JOB_KINDS:
        bits.append(f"job {payload['job_id']}")
    if payload.get("draft_revision") is not None and kind == "draft_applied":
        bits.append(f"rev {payload['draft_revision']}")
    return " · ".join(bits)


def metadata_view(event: dict[str, Any]) -> dict[str, Any]:
    """The default ``--json`` form of an event: listed metadata fields, no text."""
    view = {key: event.get(key) for key in _EVENT_METADATA_KEYS if key in event}
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    kind = event.get("kind")
    meta: dict[str, Any] = {}
    if kind == "user_message":
        if _is_tap(event):
            meta["card_tap"] = True
        else:
            meta["client_build"] = _client_build(event)
        if payload.get("turn_status"):
            meta["turn_status"] = payload["turn_status"]
    if payload.get("approval_id") and (kind == "approval_requested" or kind in _CLOSING_KINDS):
        meta["approval_id"] = payload["approval_id"]
        if kind == "approval_requested":
            meta["expires_at"] = payload.get("expires_at")
    if payload.get("job_id") and kind in _JOB_KINDS:
        meta["job_id"] = payload["job_id"]
    if payload.get("draft_revision") is not None and kind == "draft_applied":
        meta["draft_revision"] = payload["draft_revision"]
    if meta:
        view["meta"] = meta
    view["content_chars"] = len(event.get("content") or "")
    return view


def event_lines(
    events: list[dict[str, Any]],
    *,
    local_tz: tzinfo | None = None,
    last_message_at: datetime | None = None,
    width: int = 90,
    include_content: bool = False,
) -> list[str]:
    lines = []
    for event in events:
        at = _parse_time(event.get("created_at"))
        since = ""
        if event.get("kind") == "user_message":
            last_message_at = at
        elif at is not None and last_message_at is not None:
            since = f"+{(at - last_message_at).total_seconds():.1f}s"
        content = event.get("content") or ""
        text = " ".join(content.split())
        if len(text) > width:
            text = text[: width - 1] + "…"
        detail = _detail(event)
        parts = [
            f"#{event.get('sequence')}",
            _clock(event.get("created_at"), local_tz),
            f"{since:>8}",
            str(event.get("kind")),
        ]
        line = "  ".join(parts)
        if detail:
            line += f"  [{detail}]"
        if text and include_content:
            line += f"  “{text}”"
        elif content:
            line += f"  ({len(content)} chars)"
        lines.append(line)
    return lines


def _last_message_at(events: list[dict[str, Any]]) -> datetime | None:
    for event in reversed(events):
        if event.get("kind") == "user_message":
            return _parse_time(event.get("created_at"))
    return None


def card_line(card: CardState, local_tz: tzinfo | None) -> str:
    if card.state == "none":
        return "Create card: none offered in this chat"
    if card.open:
        return (
            f"Create card: OPEN since {_clock(card.requested_at, local_tz)} "
            f"(#{card.requested_sequence}, card {card.approval_id}, expires {card.expires_at})"
        )
    closed = (
        f" at {_clock(card.closed_at, local_tz)} (#{card.closed_sequence})"
        if card.closed_at
        else ""
    )
    return (
        f"Create card: not open: newest card {card.approval_id} "
        f"(#{card.requested_sequence}) {card.state}{closed}"
    )


def summary_lines(
    events: list[dict[str, Any]], pages: int, *, now: datetime, local_tz: tzinfo | None
) -> list[str]:
    lines = [f"Events: {len(events)} read in {pages} page(s), last page reached"]
    builds = installed_builds(events)
    if builds:
        for b in builds:
            lines.append(
                f"Installed build {b.build}: {b.messages} message(s), "
                f"first #{b.first_sequence} at {_clock(b.first_at, local_tz)}"
            )
    else:
        lines.append("Installed build: no creator message yet")
    lines.append(card_line(approval_state(events, now=now), local_tz))
    if events:
        lines.append(f"Last event: {_clock(events[-1].get('created_at'), local_tz)}")
    return lines


def make_fetch(*, prod: bool, timeout: float = 30.0) -> Fetch:
    env = {**admin_cli.load_env(admin_cli.REPO_ROOT / ".env"), **os.environ}
    token_key = "ADMIN_PROD_API_KEY" if prod else "ADMIN_API_KEY"
    token = env.get(token_key, "").strip()
    if not token:
        raise TrackerError(f"{token_key} is not set in {admin_cli.REPO_ROOT / '.env'}")
    base = admin_cli.PROD_URL if prod else admin_cli.LOCAL_URL

    def fetch(path: str, query: dict[str, str]) -> dict[str, Any]:
        url = base + admin_cli.resolve_path(path) + "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(
            url,
            headers={"X-Admin-Token": token, "Accept": "application/json"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise TrackerError(f"GET {path} returned {exc.code}") from exc
        except (
            urllib.error.URLError,
            OSError,
            http.client.HTTPException,
            ValueError,
        ) as exc:
            # A dropped connection mid-body or a non-JSON reply must not end a --follow run.
            raise TrackerError(f"GET {path} failed: {exc!r}") from exc

    return fetch


def _follow(
    fetch: Fetch,
    thread_id: str,
    events: list[dict[str, Any]],
    *,
    interval: float,
    page_size: int,
    local_tz: tzinfo | None,
    include_content: bool = False,
) -> None:
    last_sequence = int(events[-1]["sequence"]) if events else None
    last_message_at = _last_message_at(events)
    previous_card = approval_state(events, now=datetime.now(UTC))
    known_builds = {b.build for b in installed_builds(events)}
    print(f"Following new events every {interval:g}s (Ctrl-C to stop)", flush=True)
    while True:
        time.sleep(interval)
        try:
            new, _ = read_all_events(
                fetch, thread_id, page_size=page_size, after_sequence=last_sequence
            )
        except TrackerError as exc:
            print(f"(poll failed, will retry: {exc})", file=sys.stderr, flush=True)
            continue
        if new:
            for line in event_lines(
                new,
                local_tz=local_tz,
                last_message_at=last_message_at,
                include_content=include_content,
            ):
                print(line, flush=True)
            events.extend(new)
            last_sequence = int(new[-1]["sequence"])
            last_message_at = _last_message_at(events) or last_message_at
            for b in installed_builds(new):
                if b.build not in known_builds:
                    known_builds.add(b.build)
                    print(f"Installed build now {b.build}", flush=True)
        card = approval_state(events, now=datetime.now(UTC))
        if (card.state, card.approval_id) != (
            previous_card.state,
            previous_card.approval_id,
        ):
            print(card_line(card, local_tz), flush=True)
            previous_card = card


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="track_thread.py", description=__doc__.split("\n")[0])
    parser.add_argument("thread_id", help="creation thread id (uuid)")
    parser.add_argument("--local", action="store_true", help="read the local API, not prod")
    parser.add_argument("--follow", action="store_true", help="keep printing new events")
    parser.add_argument("--interval", type=float, default=5.0, help="seconds between polls")
    parser.add_argument("--page-size", type=int, default=100, help="events per page (max 500)")
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the events as JSON and exit (metadata only unless --include-content)",
    )
    parser.add_argument(
        "--include-content",
        action="store_true",
        help="also print message and reply text (and full events with --json)",
    )
    args = parser.parse_args(argv)

    try:
        args.thread_id = str(uuid.UUID(args.thread_id))
    except ValueError:
        print(f"error: not a thread id (uuid): {args.thread_id!r}", file=sys.stderr)
        return 2
    local_tz = datetime.now().astimezone().tzinfo
    try:
        fetch = make_fetch(prod=not args.local)
        events, pages = read_all_events(fetch, args.thread_id, page_size=args.page_size)
    except TrackerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        shown = events if args.include_content else [metadata_view(e) for e in events]
        print(json.dumps(shown, indent=2, ensure_ascii=False))
        return 0
    for line in event_lines(events, local_tz=local_tz, include_content=args.include_content):
        print(line)
    print()
    for line in summary_lines(events, pages, now=datetime.now(UTC), local_tz=local_tz):
        print(line)
    if args.follow:
        try:
            _follow(
                fetch,
                args.thread_id,
                events,
                interval=args.interval,
                page_size=args.page_size,
                local_tz=local_tz,
                include_content=args.include_content,
            )
        except KeyboardInterrupt:
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
