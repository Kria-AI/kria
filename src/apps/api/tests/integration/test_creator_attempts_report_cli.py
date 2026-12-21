"""Seeded real-Postgres journey for scripts/kria/creator-attempts-report.py (KRI-1800).

The report decides which creators Yasin and Emir invite back, so a creator it drops or
mislabels is a person invited into the same broken path, or never asked at all.

Failure catalogue, written before the script:
- an account with no activity, or whose only attempt never became a video Job, is dropped
  (the creators the ticket says nobody reported); or the totals do not add up to the accounts;
- a quiet account is labelled a failure, or a signed-in account with nothing stored reads as
  "no activity" instead of unknown;
- staff (an active internal grant) or the synthetic admin user is listed as a creator;
- a render failure a retry cleared (only `assembly_plan.cleared_failures` keeps it) reads as a
  clean success, or a failed Job older than the thread's `active_job_id` disappears (history
  taken from the current-job pointer), or a later success does not mark the failure recovered;
- an iPhone render waiting on the phone (`awaiting_device`, no reason) is called a failure, or a
  failed one (`awaiting_device` + reason) is called waiting;
- a refused chat turn counts as a success or as a system failure; an abandoned draft
  (`approval_expired`) counts as a failure; a cancelled or draft Job counts as an attempt;
- a chat failure the creator retried (the turn's own `cleared_failures`) is lost, so repeated
  errors look like one;
- a deleted project leaves no trace, instead of an unknown "deleted only" row;
- two projects of one creator count as two creators, or attempts and creators are pooled;
- chat text, a thread title, an error message, a feedback note, an account id, a name or an
  email reaches the row files or the printed summary (only the private key may hold account
  id, name and email; nothing may hold chat text);
- the render counts disagree with the creation-health report about what a failure is;
- it runs against a non-local database (the prod proxy is localhost on another port) without
  the explicit flag, or writes its files inside a git checkout, or leaves half-written files
  when the database is unreachable;
- re-running changes the codes, so rows already in Linear point at the wrong person;
- the files are readable by other users on the machine.

Added after the independent review of the first version (each reproduced before the fix):
- one failed render is counted twice, because the chat turn that approved it fails with the
  same code (and a retry logs the failure on both the turn and the Job), so every creator
  with a single failure reads as "failed twice or more";
- a project whose only Job was cancelled or is still a draft counts as "has a Job" and its
  creator drops to "signed in, no attempt"; a manual draft with clips and no chat disappears;
- a creator whose chat turn succeeded and whose phone render is still waiting reads as
  "never got a video" instead of in progress, while one who only chatted is not counted as a
  no-video project;
- a failure reason that is not a short code (free text, a file name) reaches the row files;
- model reply text stored on the turn reaches the output;
- a staff grant dated in the future hides a real creator early;
- a database named only in the URL's query string (`?host=`) passes the local-only guard, or
  a settings error prints part of the connection string before any guard runs;
- a chat-turn or render row cannot be traced back to its project for a follow-up read.

Added when the private key became opt-in (review after #2758 merged), written before the change:
- a run without `--with-key` still writes `key.csv`, or puts an account id, email or name into
  another file or the printed output instead;
- `--with-key` writes nothing, so rows can no longer be matched to people;
- a run with the key gives a person a different code than a run without it, so a key made
  later does not match rows already shared;
- a run without the key leaves an earlier run's `key.csv` in the folder without a word, so the
  folder is taken for key-free;
- the printed summary says a key was written when none was;
- the key written on request is readable by other users on the machine.

Added with the admin creator list (KRI-1807), which shares the script's rules:
- a render refused before any Job existed (a failed chat turn with the generic
  `render_dispatch_failed` code) loses its reason (`turn.error.reason`, else `error.outcome`,
  KRI-1692), so the blocker reads as a generic dispatch failure; or a free-text reason
  reaches the rows.

Each test seeds its own accounts and finds them through the private key (asked for with
`--with-key`), so rows that other tests leave on the shared database never enter an assertion.
"""

from __future__ import annotations

import csv
import json
import os
import stat
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select

from app.auth import SYNTHETIC_USER_ID
from app.database import AsyncSessionLocal, sync_session
from app.models import (
    ContentPlan,
    CreationThread,
    CreationThreadDeletion,
    CreationThreadEvent,
    CreatorAgentTurn,
    InternalAccountGrant,
    Job,
    MobileSession,
    Persona,
    PlanItem,
    User,
    VideoFeedback,
)
from app.services.creation_health import creation_health

SCRIPT = Path(__file__).resolve().parents[5] / "scripts" / "kria" / "creator-attempts-report.py"
SECRET = "SECRETCHATWORDXYZ"
NOW = datetime.now(UTC).replace(microsecond=0)


# ── seeding ──────────────────────────────────────────────────────────────────


def account(label: str, *, name: str | None = None) -> uuid.UUID:
    user_id = uuid.uuid4()
    with sync_session() as db:
        db.add(
            User(
                id=user_id,
                email=f"{label}-{user_id.hex[:8]}@report.test",
                name=name,
                created_at=NOW - timedelta(days=10),
            )
        )
        db.commit()
    return user_id


def phone_session(owner: uuid.UUID) -> None:
    with sync_session() as db:
        db.add(
            MobileSession(
                user_id=owner,
                token_hash=uuid.uuid4().hex,
                family_id=uuid.uuid4(),
                provider="apple",
                expires_at=NOW + timedelta(days=30),
                last_used_at=NOW - timedelta(days=2),
            )
        )
        db.commit()


def project(
    owner: uuid.UUID,
    *,
    media: int = 1,
    messages: int = 0,
    fmt: str = "montage",
    at: datetime | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    """A chat project: thread + its plan item, with `messages` creator messages."""
    at = at or NOW - timedelta(days=3)
    thread_id, item_id = uuid.uuid4(), uuid.uuid4()
    with sync_session() as db:
        persona = db.scalar(select(Persona.id).where(Persona.user_id == owner))
        if persona is None:
            persona = uuid.uuid4()
            db.add(Persona(id=persona, user_id=owner, persona_status="ready", persona={}))
            db.flush()
        plan_id = uuid.uuid4()
        db.add(ContentPlan(id=plan_id, user_id=owner, persona_id=persona))
        db.flush()
        db.add(
            PlanItem(
                id=item_id,
                content_plan_id=plan_id,
                position=1,
                idea=SECRET,
                edit_format=fmt,
                item_status="awaiting_clips",
            )
        )
        db.flush()
        db.add(
            CreationThread(
                id=thread_id,
                creator_id=owner,
                runtime_version=2,
                content_plan_id=plan_id,
                active_plan_item_id=item_id,
                title=SECRET,
                state={
                    "media": [{"media_id": f"m{i}", "filename": SECRET} for i in range(media)],
                    "media_count": media,
                    "edit_format": fmt,
                },
                created_at=at,
            )
        )
        db.commit()
    for _ in range(messages):
        event(thread_id, "user_message", at=at)
    return thread_id, item_id


def event(thread_id: uuid.UUID, event_type: str, *, at: datetime) -> uuid.UUID:
    with sync_session() as db:
        last = db.scalar(
            select(func.max(CreationThreadEvent.sequence)).where(
                CreationThreadEvent.thread_id == thread_id
            )
        )
        n = 0 if last is None else int(last) + 1
        row = CreationThreadEvent(
            thread_id=thread_id,
            sequence=n,
            revision=n,
            role="user" if event_type == "user_message" else "assistant",
            event_type=event_type,
            content=SECRET,
            payload={"text": SECRET},
            created_at=at,
        )
        db.add(row)
        db.commit()
        return row.id


def turn(
    thread_id: uuid.UUID,
    status: str,
    *,
    at: datetime,
    error: dict | None = None,
    plan: dict | None = None,
) -> None:
    source = event(thread_id, "user_message", at=at)
    with sync_session() as db:
        db.add(
            CreatorAgentTurn(
                thread_id=thread_id,
                source_event_id=source,
                client_event_id=f"t-{uuid.uuid4().hex}",
                request_digest=uuid.uuid4().hex,
                status=status,
                error=error,
                plan_json=plan,
                created_at=at,
                completed_at=at,
            )
        )
        db.commit()


def job(
    owner: uuid.UUID,
    status: str,
    *,
    at: datetime,
    item: uuid.UUID | None = None,
    reason: str | None = None,
    cleared: list[dict] | None = None,
) -> uuid.UUID:
    job_id = uuid.uuid4()
    with sync_session() as db:
        db.add(
            Job(
                id=job_id,
                user_id=owner,
                status=status,
                job_type="default",
                mode="generative",
                raw_storage_path=f"raw/{SECRET}.mp4",
                error_detail=SECRET,
                failure_reason=reason,
                content_plan_item_id=item,
                assembly_plan={"cleared_failures": cleared} if cleared else {"note": SECRET},
                created_at=at,
            )
        )
        db.commit()
    return job_id


def point_thread_at(thread_id: uuid.UUID, job_id: uuid.UUID) -> None:
    with sync_session() as db:
        db.get(CreationThread, thread_id).active_job_id = job_id
        db.commit()


async def cleanup(*owners: uuid.UUID) -> None:
    async with AsyncSessionLocal() as db:
        # Jobs reference users without a cascade; plan items reference jobs back.
        await db.execute(
            CreationThread.__table__.update()
            .where(CreationThread.creator_id.in_(owners))
            .values(active_job_id=None)
        )
        await db.execute(delete(VideoFeedback).where(VideoFeedback.user_id.in_(owners)))
        await db.execute(delete(Job).where(Job.user_id.in_(owners)))
        await db.execute(delete(User).where(User.id.in_(owners)))
        await db.commit()


# ── running ──────────────────────────────────────────────────────────────────


def run(*args: str, db_url: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if db_url:
        env["DATABASE_URL"] = db_url
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env
    )


def read(out: Path) -> tuple[dict, list[dict], list[dict], dict[str, dict]]:
    with (out / "creators.csv").open() as f:
        creators = list(csv.DictReader(f))
    with (out / "attempts.csv").open() as f:
        attempts = list(csv.DictReader(f))
    with (out / "key.csv").open() as f:
        key = {row["account_id"]: row for row in csv.DictReader(f)}
    summary = json.loads((out / "summary.json").read_text())
    return summary, creators, attempts, key


def mine(owner, key, creators, attempts):
    code = key[str(owner)]["code"]
    row = next(r for r in creators if r["code"] == code)
    return row, [a for a in attempts if a["code"] == code]


# ── tests ────────────────────────────────────────────────────────────────────


async def test_every_account_gets_one_bucket_and_every_attempt_is_counted(tmp_path):
    out = tmp_path / "report"
    recent = NOW - timedelta(days=3)

    quiet = account("quiet")
    signed_in = account("signedin")
    phone_session(signed_in)
    staff = account("staff")
    with sync_session() as db:
        db.add(
            InternalAccountGrant(
                creator_id=staff, status="active", granted_by="test", idempotency_key="k"
            )
        )
        db.commit()

    no_video = account("novideo", name=f"Name {SECRET}")
    project(no_video, media=2, messages=1, fmt="talking")

    # Failed, retried in place, then finished: only the Job's retry log keeps the failure.
    retried = account("retried")
    _, item = project(retried, messages=1)
    job(
        retried,
        "variants_ready",
        at=recent,
        item=item,
        cleared=[{"reason": "render_oom", "at": (recent + timedelta(minutes=5)).isoformat()}],
    )

    # Project 1: an old failed Job, then a newer finished one the thread now points at.
    # Project 2: an iPhone render that failed and was never retried.
    mixed = account("mixed")
    thread1, item1 = project(mixed, messages=1)
    job(mixed, "processing_failed", at=recent, item=item1, reason="user_clip_unusable")
    newer = job(mixed, "variants_ready", at=recent + timedelta(hours=1), item=item1)
    point_thread_at(thread1, newer)
    _, item2 = project(mixed, messages=1, fmt="talking")
    job(mixed, "awaiting_device", at=recent, item=item2, reason="export_failed")

    waiting = account("waiting")
    _, item = project(waiting, messages=1)
    job(waiting, "awaiting_device", at=recent, item=item)

    refused = account("refused")
    thread, item = project(refused)
    turn(
        thread,
        "completed",
        at=recent,
        plan={"diagnostics": {"outcome": {"kind": "refused", "code": "unsupported_effect"}}},
    )
    turn(thread, "failed", at=recent, error={"code": "approval_expired", "error_message": SECRET})
    job(refused, "cancelled", at=recent, item=item)
    job(refused, "draft", at=recent, item=item)

    disliked = account("disliked")
    _, item = project(disliked, messages=1)
    finished = job(disliked, "variants_ready", at=recent, item=item)
    with sync_session() as db:
        db.add(VideoFeedback(user_id=disliked, job_id=finished, signal="down", note=SECRET))
        db.commit()

    deleted = account("deleted")
    with sync_session() as db:
        db.add(CreationThreadDeletion(thread_id=uuid.uuid4(), creator_id=deleted))
        db.commit()

    # One chat failure retried and failed again: two failed attempts with the same code.
    repeat = account("repeat")
    thread, _ = project(repeat)
    turn(
        thread,
        "failed",
        at=recent,
        error={"code": "plan_ai_timeout", "error_message": SECRET},
        plan={
            "diagnostics": {
                "cleared_failures": [
                    {"reason": "plan_ai_timeout", "at": (recent - timedelta(hours=1)).isoformat()}
                ]
            }
        },
    )

    owners = [
        quiet, signed_in, staff, no_video, retried, mixed, waiting, refused, disliked,
        deleted, repeat,
    ]  # fmt: skip
    try:
        done = run("--out-dir", str(out), "--with-key")
        assert done.returncode == 0, done.stderr
        summary, creators, attempts, key = read(out)

        # Staff and the synthetic admin user are never creators.
        assert str(staff) not in key
        assert str(SYNTHETIC_USER_ID) not in key
        assert summary["accounts"]["excluded_internal"] >= 1
        # Totals reconcile: every account is either excluded or in exactly one bucket.
        accounts = summary["accounts"]
        assert accounts["total"] == (
            accounts["excluded_internal"] + accounts["excluded_synthetic"] + accounts["creators"]
        )
        assert sum(summary["buckets"].values()) == accounts["creators"] == len(creators)
        assert len({r["code"] for r in creators}) == len(creators)

        def bucket(owner):
            return mine(owner, key, creators, attempts)[0]["bucket"]

        assert bucket(quiet) == "no_activity"
        assert bucket(signed_in) == "signed_in_no_attempt"
        assert bucket(no_video) == "project_no_video"
        assert bucket(retried) == "failed_recovered"
        assert bucket(mixed) == "failed_unrecovered"
        assert bucket(waiting) == "only_in_progress"
        assert bucket(refused) == "refused_or_blocked"
        assert bucket(disliked) == "finished_thumbs_down"
        assert bucket(deleted) == "deleted_projects_only"
        assert bucket(repeat) == "failed_unrecovered"

        assert mine(quiet, key, creators, attempts)[0]["affected"] == "no"
        # Records cannot tell whether these people hit a problem: unknown, never "no".
        for owner in (signed_in, waiting, deleted):
            assert mine(owner, key, creators, attempts)[0]["affected"] == "unknown"
        for owner in (no_video, retried, mixed, refused, disliked, repeat):
            assert mine(owner, key, creators, attempts)[0]["affected"] == "yes"

        # An attempt that never became a Job is still an attempt.
        row, rows = mine(no_video, key, creators, attempts)
        assert [(a["kind"], a["outcome"], a["format"]) for a in rows] == [
            ("project", "no_video", "talking")
        ]

        # The retried failure survives the retry and is marked recovered.
        row, rows = mine(retried, key, creators, attempts)
        failed = [a for a in rows if a["outcome"] == "failed"]
        assert [(a["reason"], a["from_retry_log"], a["recovered_later"]) for a in failed] == [
            ("render_oom", "yes", "yes")
        ]
        assert [a["outcome"] for a in rows if a["kind"] == "render"].count("success") == 1
        assert row["evidence"] == "full"

        # History comes from Jobs, not the thread's current-job pointer; two projects, one person.
        row, rows = mine(mixed, key, creators, attempts)
        renders = sorted(
            (a["reason"], a["outcome"], a["recovered_later"]) for a in rows if a["kind"] == "render"
        )
        assert renders == [
            ("", "success", "no"),
            ("export_failed", "failed", "no"),
            ("user_clip_unusable", "failed", "yes"),
        ]
        assert row["projects"] == "2"
        assert len({a["project"] for a in rows}) == 2
        assert row["formats"] == "montage|talking"

        # Waiting on the phone is not a failure.
        _, rows = mine(waiting, key, creators, attempts)
        assert [(a["kind"], a["outcome"]) for a in rows] == [("render", "in_progress")]

        # Refused is its own class; abandoned is not a failure; cancelled/draft Jobs not attempts.
        _, rows = mine(refused, key, creators, attempts)
        assert sorted((a["kind"], a["outcome"], a["reason"]) for a in rows) == [
            ("chat_turn", "abandoned", "approval_expired"),
            ("chat_turn", "refused", "unsupported_effect"),
        ]

        row, _ = mine(disliked, key, creators, attempts)
        assert (row["thumbs_down"], row["finished_videos"]) == ("1", "1")

        row, rows = mine(deleted, key, creators, attempts)
        assert row["deleted_projects"] == "1"
        assert [(a["kind"], a["outcome"], a["evidence"]) for a in rows] == [
            ("deleted_project", "deleted", "tombstone_only")
        ]

        # Repeated chat errors stay two attempts with one code.
        row, rows = mine(repeat, key, creators, attempts)
        assert row["failed"] == "2"
        assert row["failure_codes"] == "plan_ai_timeout:2"
        assert row["chat_errors_shown"] == "0"

        # Distinct creators and attempts are counted separately.
        assert summary["affected"]["creators"] >= 6
        assert summary["affected"]["attempts"] >= summary["affected"]["creators"]

        # Nothing private outside the key; no chat text anywhere.
        rows_text = (out / "creators.csv").read_text() + (out / "attempts.csv").read_text()
        public = rows_text + (out / "summary.json").read_text() + done.stdout + done.stderr
        assert SECRET not in public
        assert SECRET not in (out / "key.csv").read_text().replace(f"Name {SECRET}", "")
        for owner in owners:
            assert str(owner) not in public
            assert "@report.test" not in public

        # Files are private to this user; a re-run keeps every code.
        for name in ("creators.csv", "attempts.csv", "key.csv", "summary.json"):
            assert stat.S_IMODE((out / name).stat().st_mode) == 0o600
        first = {k: v["code"] for k, v in key.items() if k in {str(o) for o in owners}}
        again = run("--out-dir", str(out), "--with-key")
        assert again.returncode == 0, again.stderr
        _, _, _, key2 = read(out)
        assert {k: key2[k]["code"] for k in first} == first
    finally:
        await cleanup(*owners)


def draft_without_chat(owner: uuid.UUID, *, at: datetime) -> uuid.UUID:
    """A manual draft: a plan item holding clips and a draft Job, with no chat thread."""
    item_id = uuid.uuid4()
    with sync_session() as db:
        persona = uuid.uuid4()
        db.add(Persona(id=persona, user_id=owner, persona_status="ready", persona={}))
        db.flush()
        plan_id = uuid.uuid4()
        db.add(ContentPlan(id=plan_id, user_id=owner, persona_id=persona, created_at=at))
        db.flush()
        db.add(
            PlanItem(
                id=item_id,
                content_plan_id=plan_id,
                position=1,
                idea=SECRET,
                edit_format="montage",
                item_status="awaiting_clips",
                clip_gcs_paths=[f"clips/{SECRET}.mov"],
            )
        )
        db.commit()
    job(owner, "draft", at=at, item=item_id)
    return item_id


async def test_one_event_counts_once_and_quiet_dropoffs_are_kept(tmp_path):
    out = tmp_path / "review"
    recent = NOW - timedelta(days=3)
    reply = {"reply": SECRET, "say": [SECRET]}

    # The approved render failed: the Job fails and its chat turn fails with the same code.
    paired = account("paired")
    paired_thread, item = project(paired, messages=1)
    turn(
        paired_thread,
        "failed",
        at=recent,
        error={"code": "render_oom", "error_message": SECRET},
        plan=reply,
    )
    job(paired, "processing_failed", at=recent, item=item, reason="render_oom")

    # The same failure, retried from chat and then finished: both retry logs keep it.
    paired_retry = account("pairedretry")
    thread, item = project(paired_retry, messages=1)
    logged = [{"reason": "render_oom", "at": (recent + timedelta(minutes=5)).isoformat()}]
    turn(
        thread, "completed", at=recent, plan={**reply, "diagnostics": {"cleared_failures": logged}}
    )
    job(paired_retry, "variants_ready", at=recent, item=item, cleared=logged)

    # An older chat project: the creator was shown a failure and the only Job was cancelled.
    cancelled_only = account("cancelledonly")
    thread, item = project(cancelled_only, media=2, messages=1)
    event(thread, "assistant_render_failed", at=recent)
    job(cancelled_only, "cancelled", at=recent, item=item)

    draft_only = account("draftonly")
    draft_without_chat(draft_only, at=recent)

    # Chat went fine and the phone has not finished the render yet.
    waiting_v2 = account("waitingv2")
    thread, item = project(waiting_v2, messages=1)
    turn(thread, "completed", at=recent, plan=reply)
    job(waiting_v2, "awaiting_device", at=recent, item=item)

    # Chatted, got answers, never rendered anything.
    talked_only = account("talkedonly")
    thread, _ = project(talked_only, messages=1)
    turn(thread, "completed", at=recent, plan=reply)

    odd_reason = account("oddreason")
    _, item = project(odd_reason, messages=1)
    job(odd_reason, "processing_failed", at=recent, item=item, reason=f"Bad file {SECRET}.mp4")

    future_staff = account("futurestaff")
    with sync_session() as db:
        db.add(
            InternalAccountGrant(
                creator_id=future_staff,
                status="active",
                granted_by="test",
                idempotency_key="future",
                effective_at=NOW + timedelta(days=10),
            )
        )
        db.commit()

    owners = [
        paired, paired_retry, cancelled_only, draft_only, waiting_v2, talked_only, odd_reason,
        future_staff,
    ]  # fmt: skip
    try:
        done = run("--out-dir", str(out), "--with-key")
        assert done.returncode == 0, done.stderr
        _, creators, attempts, key = read(out)

        # One failed render is one failure, though two records (turn and Job) carry it.
        row, rows = mine(paired, key, creators, attempts)
        assert (row["bucket"], row["failed"], row["failure_codes"]) == (
            "failed_unrecovered",
            "1",
            "render_oom:1",
        )
        failed = sorted((a["kind"], a["same_event_as_render"]) for a in rows)
        assert failed == [("chat_turn", "yes"), ("render", "no")]
        # Either row leads back to its project for a follow-up read.
        assert {a["thread_ref"] for a in rows} == {str(paired_thread)}

        row, rows = mine(paired_retry, key, creators, attempts)
        assert (row["bucket"], row["failed"], row["failed_recovered"]) == (
            "failed_recovered",
            "1",
            "1",
        )

        row, rows = mine(cancelled_only, key, creators, attempts)
        assert (row["bucket"], row["affected"]) == ("project_no_video", "yes")
        assert (row["no_video_projects"], row["chat_errors_shown"]) == ("1", "1")
        assert [(a["kind"], a["outcome"]) for a in rows] == [("project", "no_video")]

        row, rows = mine(draft_only, key, creators, attempts)
        assert (row["bucket"], row["projects"]) == ("project_no_video", "1")
        assert [(a["kind"], a["outcome"], a["thread_ref"]) for a in rows] == [
            ("project", "no_video", "")
        ]

        row, _ = mine(waiting_v2, key, creators, attempts)
        assert (row["bucket"], row["affected"], row["no_video_projects"]) == (
            "only_in_progress",
            "unknown",
            "0",
        )

        row, _ = mine(talked_only, key, creators, attempts)
        assert (row["bucket"], row["no_video_projects"]) == ("project_no_video", "1")

        # A reason that is not a short code never reaches the rows.
        row, rows = mine(odd_reason, key, creators, attempts)
        assert [a["reason"] for a in rows if a["outcome"] == "failed"] == ["other"]
        assert row["failure_codes"] == "other:1"

        # A grant that has not started yet does not hide the creator.
        assert str(future_staff) in key

        public = (
            (out / "creators.csv").read_text()
            + (out / "attempts.csv").read_text()
            + (out / "summary.json").read_text()
            + done.stdout
            + done.stderr
        )
        assert SECRET not in public
        assert SECRET not in (out / "key.csv").read_text()
    finally:
        await cleanup(*owners)


async def test_render_counts_match_the_creation_health_report(tmp_path):
    """Same seed, same day: the two reports agree on success, failure and in-progress."""
    day = datetime(1200, 1, 1, tzinfo=UTC) + timedelta(days=uuid.uuid4().int % 300_000)
    owner = account("parity")
    _, item = project(owner, at=day)
    job(owner, "variants_ready", at=day, item=item)
    job(owner, "processing_failed", at=day, item=item, reason="render_oom")
    job(owner, "awaiting_device", at=day, item=item, reason="export_failed")
    job(owner, "awaiting_device", at=day, item=item)
    job(owner, "posting_failed", at=day, item=item)
    job(owner, "failed", at=day, item=item, reason="kria_dispatch_aborted")
    job(owner, "cancelled", at=day, item=item)
    job(
        owner,
        "variants_ready",
        at=day,
        item=item,
        cleared=[{"reason": "render_oom", "at": (day + timedelta(hours=2)).isoformat()}],
    )
    out = tmp_path / "parity"
    try:
        done = run("--out-dir", str(out), "--with-key")
        assert done.returncode == 0, done.stderr
        _, creators, attempts, key = read(out)
        _, rows = mine(owner, key, creators, attempts)
        mine_counts = {"success": 0, "failed": 0, "in_progress": 0}
        for a in rows:
            if a["kind"] == "render":
                mine_counts[a["outcome"]] += 1
                assert a["evidence"] == "partial_older_than_30d"

        async with AsyncSessionLocal() as db:
            health = await creation_health(db, days=1, now=day + timedelta(hours=12))
        renders = health["renders"]
        assert mine_counts == {
            "success": renders["successes"],
            "failed": renders.get("failed", 0),
            "in_progress": renders["in_progress"],
        }
        assert mine_counts == {"success": 3, "failed": 4, "in_progress": 1}
    finally:
        await cleanup(owner)


async def test_the_key_is_written_only_when_asked(tmp_path):
    out = tmp_path / "plain"
    owner = account("keyless", name=f"Name {SECRET}")
    phone_session(owner)
    try:
        # Default run: the rows and the summary, no key, nothing that names a person.
        plain = run("--out-dir", str(out))
        assert plain.returncode == 0, plain.stderr
        assert sorted(p.name for p in out.iterdir()) == [
            ".salt",
            "attempts.csv",
            "creators.csv",
            "summary.json",
        ]
        written = "".join((out / n).read_text() for n in ("creators.csv", "attempts.csv"))
        shown = written + (out / "summary.json").read_text() + plain.stdout + plain.stderr
        assert str(owner) not in shown
        assert "@report.test" not in shown
        assert SECRET not in shown
        assert "key.csv (private)" not in plain.stdout
        plain_codes = {
            r["code"] for r in csv.DictReader((out / "creators.csv").read_text().splitlines())
        }

        # Asked for: the key appears, private, and gives the person the same code as before.
        keyed = run("--out-dir", str(out), "--with-key")
        assert keyed.returncode == 0, keyed.stderr
        assert stat.S_IMODE((out / "key.csv").stat().st_mode) == 0o600
        _, _, _, key = read(out)
        assert key[str(owner)]["email"].endswith("@report.test")
        assert key[str(owner)]["code"] in plain_codes
        assert "key.csv (private)" in keyed.stdout

        # A later run without the flag leaves that key as it is and says it is still there.
        before = (out / "key.csv").read_bytes()
        again = run("--out-dir", str(out))
        assert again.returncode == 0, again.stderr
        assert (out / "key.csv").read_bytes() == before
        assert "key.csv" in again.stderr
        assert "@report.test" not in again.stdout + again.stderr
    finally:
        await cleanup(owner)


async def test_a_render_refused_before_any_job_keeps_its_reason(tmp_path):
    out = tmp_path / "prejob"
    owner = account("prejob")
    thread, _ = project(owner, messages=1, fmt="talking")
    recent = NOW - timedelta(days=1)
    turn(
        thread,
        "failed",
        at=recent,
        error={
            "code": "render_dispatch_failed",
            "outcome": "speech_cleanup_unavailable_on_phone",
            "error_message": SECRET,
        },
    )
    turn(
        thread,
        "failed",
        at=recent + timedelta(minutes=5),
        error={"code": "render_dispatch_failed", "reason": f"{SECRET} sentence"},
    )
    try:
        done = run("--out-dir", str(out), "--with-key")
        assert done.returncode == 0, done.stderr
        _, creators, attempts, key = read(out)
        row, rows = mine(owner, key, creators, attempts)
        assert row["bucket"] == "failed_unrecovered"
        assert [(a["kind"], a["outcome"], a["detail"]) for a in rows] == [
            ("chat_turn", "failed", "speech_cleanup_unavailable_on_phone"),
            ("chat_turn", "failed", "other"),
        ]
        assert {a["reason"] for a in rows} == {"render_dispatch_failed"}
        assert SECRET not in (out / "attempts.csv").read_text()
    finally:
        await cleanup(owner)


def test_refuses_a_non_local_database_without_the_explicit_flag(tmp_path):
    for url in (
        "postgresql://nova@remote-db.invalid:5432/nova",
        # `fly proxy 15432:5432 -a nova-db` makes production look like localhost.
        "postgresql://postgres@localhost:15432/nova",
        # The driver honours a host given only in the query string.
        "postgresql://nova@/nova?host=remote-db.invalid",
        "postgresql://nova@localhost/nova?port=15432",
    ):
        done = run("--out-dir", str(tmp_path / "x"), db_url=url)
        assert done.returncode == 2
        assert "--allow-prod" in done.stderr
        assert "remote-db" not in done.stderr and "15432" not in done.stderr
    assert not (tmp_path / "x").exists()


def test_refuses_to_write_inside_a_git_checkout():
    inside = SCRIPT.parent / "creator-report-should-not-exist"
    done = run("--out-dir", str(inside))
    assert done.returncode == 2
    assert "git" in done.stderr
    assert not inside.exists()


def test_unreachable_database_leaves_no_files(tmp_path):
    out = tmp_path / "down"
    done = run(
        "--out-dir",
        str(out),
        "--allow-prod",
        db_url="postgresql://postgres:postgres@127.0.0.1:1/none",
    )
    assert done.returncode == 1
    assert "postgres:postgres" not in done.stderr and "127.0.0.1" not in done.stderr
    assert not any(p.suffix in {".csv", ".json"} for p in out.glob("*")) if out.exists() else True


def test_a_settings_error_never_prints_the_connection_string(tmp_path):
    env = dict(os.environ)
    env["DATABASE_URL"] = "postgresql://postgres:postgres@127.0.0.1:15432/none"
    env["KRIA_TURN_LEASE_SECONDS"] = "not-a-number"
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--out-dir", str(tmp_path / "s"), "--allow-prod"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert done.returncode == 1
    shown = done.stdout + done.stderr
    assert "Traceback" not in shown
    assert "127.0.0.1" not in shown and "15432" not in shown and "postgres:" not in shown
    assert not (tmp_path / "s").exists()
