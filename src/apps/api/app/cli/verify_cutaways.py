"""CLI: drive the generated-cutaway paths end to end and save what happened (KRI-1818).

    cd src/apps/api
    .venv/bin/python -m app.cli.verify_cutaways --out /tmp/cutaways --scenario all

It runs the real services, ledger and storage code against a scratch Postgres database. fal is
`app/services/fal_fake.py` behind the real transport, OpenAI is a stub, storage is a folder under
``--out``, and a connection that leaves this machine raises. One run at a time holds a database.
Each scenario writes ``<slug>.json`` (every check, the operation, its ledger row, what fal
received) and ``<slug>.png``; ``report.json`` sums them up. Exit 1 when a check fails.
``--repeat N`` runs each scenario N times and reports p50 and p90.

``boot-ready`` is the one scenario that spends money. It needs ``--live-fal``, a real FAL_KEY in
the environment and a database named like ``nova_live_test``, and it never runs under ``all``. A
second run resumes the first take instead of paying again; ``--take`` names another one. What was
paid is remembered only in that database, so do not drop it between runs.

The last eleven place a clip on an edit through the creator's routes (KRI-1817). They use the test
suite's edits, so they need the development dependencies. ``scene-regress`` runs on trunk too.

``image-regress`` uses only code that exists on trunk: copy this file into a trunk worktree, run
it there too, then compare the two with ``--compare trunk/image-regress.json
head/image-regress.json``.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import io
import json
import os
import signal
import socket
import statistics
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

LIVE_BUDGET_USD = 10.0
DATABASE_LOCK = 2026121801
RUN_PREFIX = "verify-cutaways:"
FONT = str(Path(__file__).resolve().parents[2] / "assets" / "fonts" / "Inter-Regular.ttf")
MODEL = "alibaba/happy-wan/prime/text-to-video"
# Request 09 of "fal model routing and 11 tested prompts v1", word for word.
BOOT = {
    "prompt": (
        "High-end football boot commercial. Extreme close up tracking sideways at turf level "
        "in a midnight navy floodlit stadium. Only two shins in dark socks and neon citron "
        "football boots below knee, controlling a single white and black football on "
        "dew-soaked real green grass. One clean decisive outside-foot dribble to the right "
        "launches the ball out of frame, wet turf sprays in beautiful ultra slow motion. "
        "Tight focus, rich blacks and silver backlight. One shot. Anonymous athlete, no "
        "faces, no logos or text."
    ),
    "duration": 3,
    "resolution": "720p",
    "aspect_ratio": "9:16",
    "audio": False,
}


def configure(args: argparse.Namespace) -> None:
    """Fix the environment before any app module reads it."""
    url = os.environ.get("DATABASE_URL", "")
    recorded = Path(__file__).resolve().parents[5] / ".dev" / "test-db-url"
    if not url and recorded.exists():
        url = recorded.read_text().strip()
    name = urlparse(url).path.lstrip("/")
    if not name.endswith("_test"):
        sys.exit("DATABASE_URL must name a scratch database ending in _test")
    if ("live" in name.split("_")) != args.live_fal:
        sys.exit("Live fal runs only on a *_live_test database, and fake scenarios never do")
    if args.live_fal and not os.environ.get("FAL_KEY"):
        sys.exit("--live-fal needs FAL_KEY in the environment")
    storage = args.out.resolve() / "storage"
    storage.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        DATABASE_URL=url,
        STORAGE_PROVIDER="local",
        STORAGE_BUCKET="verify-cutaways",
        E2E_FIXTURES="true",
        LOCAL_STORAGE_ROOT=str(storage),
        REDIS_URL="redis://127.0.0.1:1/0",
        TOKEN_ENCRYPTION_KEY="verify-cutaways",
        ALLOWED_ORIGINS='["http://localhost:3000"]',
        ADMIN_API_KEY="verify-cutaways",
        OPENAI_API_KEY="fake",
        GEMINI_API_KEY="",
        ANTHROPIC_API_KEY="",
        AI_USAGE_ENVIRONMENT="development",
        AI_DEVELOPMENT_MONTHLY_BUDGET_USD="25",
        AI_FAL_MONTHLY_BUDGET_USD=str(LIVE_BUDGET_USD),
        AI_FAL_VIDEO_BUDGET_USD=str(LIVE_BUDGET_USD),
        FAL_FAKE_TRANSPORT="false",
    )
    if not args.live_fal:
        os.environ["FAL_KEY"] = "fake-fal-key"
        _stay_on_this_machine()


def _stay_on_this_machine() -> None:
    connect = socket.socket.connect

    def local_only(sock, address):  # noqa: ANN001, ANN202
        if sock.family != socket.AF_UNIX and address[0] not in {"127.0.0.1", "::1"}:
            raise RuntimeError(f"verify_cutaways refused a real connection to {address}")
        return connect(sock, address)

    socket.socket.connect = local_only


def hold_database() -> Any:
    """Recovery sweeps act on every row."""
    from sqlalchemy import text

    from app.database import sync_engine

    lock = sync_engine.connect()
    if not lock.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": DATABASE_LOCK}):
        sys.exit("Another run or test holds this database")
    return lock


class Run:
    def __init__(self, slug: str, out: Path, *, live: bool = False) -> None:
        from sqlalchemy.orm import Session

        from app.agents._runtime import RunContext
        from app.database import sync_engine

        self.slug, self.out = slug, out
        self.db = Session(sync_engine, expire_on_commit=False)
        self.user, self.item = self._creator("cutaway-live@example.test" if live else None)
        self.ctx = RunContext(
            creator_id=str(self.user.id),
            usage_purpose="manual_qa",
            test_run_id=f"{RUN_PREFIX}{'live' if live else uuid.uuid4()}",
            estimated_max_cost_usd=LIVE_BUDGET_USD,
            reservation_approved=True,
        )
        self.checks: list[dict[str, Any]] = []
        self.evidence: dict[str, Any] = {}
        self.timings: dict[str, float] = {}
        self.frames: list[Any] = []
        self.queue: list[tuple[str, uuid.UUID, int, int]] = []
        self.by_hand: str | None = None

    def _creator(self, email: str | None):  # noqa: ANN202
        from sqlalchemy import select

        from app.models import ContentPlan, Persona, PlanItem, User
        from app.services.generated_media_consent import GENERATED_MEDIA_CONSENT_VERSION

        email = email or f"cutaway-{uuid.uuid4()}@example.test"
        user = self.db.scalar(select(User).where(User.email == email))
        if user is None:
            user = User(
                email=email, generated_media_consent_version=GENERATED_MEDIA_CONSENT_VERSION
            )
            self.db.add(user)
            self.db.flush()
            persona = Persona(user_id=user.id)
            self.db.add(persona)
            self.db.flush()
            plan = ContentPlan(user_id=user.id, persona_id=persona.id)
            self.db.add(plan)
            self.db.flush()
            self.db.add(PlanItem(content_plan_id=plan.id, position=0, idea="dribbling"))
            self.db.commit()
        item = self.db.scalar(
            select(PlanItem).join(ContentPlan).where(ContentPlan.user_id == user.id)
        )
        return user, item

    def check(self, name: str, passed: bool, saw: Any = None) -> None:
        self.checks.append({"check": name, "passed": bool(passed), "saw": saw})

    def ledger(self, operation: Any) -> dict[str, Any] | None:
        from sqlalchemy import text

        row = (
            self.db.execute(
                text(
                    "SELECT status, provider, feature, requested_model, resolved_model, "
                    "price_version, usage_purpose, provider_request_id, "
                    "estimated_cost_usd::float AS estimated_cost_usd, "
                    "settled_cost_usd::float AS settled_cost_usd, usage_json "
                    "FROM ai_cost_reservations WHERE id = :id"
                ),
                {"id": operation.reservation_id},
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row else None

    def operation(self, operation_id: uuid.UUID) -> Any:
        from app.models import GeneratedMediaOperation

        self.db.rollback()
        self.db.expire_all()
        return self.db.get(GeneratedMediaOperation, operation_id)

    def stored(self, path: str) -> Path:
        return Path(os.environ["LOCAL_STORAGE_ROOT"]) / path

    def files(self) -> list[str]:
        root = self.stored(f"users/{self.user.id}")
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())

    def take_over_queue(self, jobs: Any) -> None:
        jobs.enqueue_poll = lambda op, *, attempt, countdown: self.queue.append(
            ("poll", op, attempt, countdown)
        )
        jobs.enqueue_admission = lambda op: self.queue.append(("admit", op, 0, 0))
        jobs.enqueue_poster = lambda asset_id: None

    def submit(self, client: Any, *, take: str = "take-1", payload: dict | None = None) -> Any:
        from sqlalchemy.orm import Session

        from app.database import sync_engine
        from app.services import fal_video_jobs as jobs

        self.take_over_queue(jobs)
        payload = payload or BOOT
        with Session(sync_engine, expire_on_commit=False) as db:
            return jobs.submit_video_job(
                db,
                owner_id=self.user.id,
                item_id=self.item.id,
                take_key=take,
                model=MODEL,
                payload=payload,
                approved_digest=jobs.quote_video_job(MODEL, payload).approved_digest,
                ctx=self.ctx,
                client=client,
            )

    def drain(self, client: Any, *, real_time: bool = False) -> None:
        from app.services import fal_video_jobs as jobs

        while self.queue:
            kind, operation_id, attempt, countdown = self.queue.pop(0)
            if real_time:
                time.sleep(countdown)
            started = time.monotonic()
            if kind == "poll":
                outcome = jobs.poll_video_job(operation_id, attempt=attempt, client=client)
            else:
                outcome = jobs.admit_video_job(operation_id)
            self.evidence.setdefault("tasks", []).append(
                [kind, outcome, round(time.monotonic() - started, 3)]
            )

    def reconcile(self, minutes: int) -> None:
        """Make this creator's rows ``minutes`` older, then run the recovery sweep."""
        from sqlalchemy import text

        from app.services.generated_media import reconcile_generated_media

        self.db.execute(
            text(
                "UPDATE generated_media_operations SET "
                "updated_at = updated_at - make_interval(mins => :minutes) WHERE user_id = :id"
            ),
            {"minutes": minutes, "id": self.user.id},
        )
        self.db.commit()
        self.evidence.setdefault("reconcile", []).append(reconcile_generated_media(self.db))

    def record(self, operation: Any, fake: Any = None) -> None:
        from app.routes.admin_generated_media import AdminGeneratedMedia

        fields = set(AdminGeneratedMedia.model_fields) - {"ledger_status", "actual_is_estimate"}
        ledger = self.ledger(operation)
        self.evidence["operation"] = {name: getattr(operation, name) for name in sorted(fields)}
        self.evidence["request_metadata"] = operation.request_metadata
        self.evidence["ledger"] = ledger
        self.evidence["visuals_files"] = self.files()
        if fake is not None:
            self.evidence["fal_submits"] = len(fake.submits)
            self.evidence["fal_calls"] = [f"{r.method} {r.url.path}" for r in fake.requests]

    def add_frames(self, path: Path, count: int = 4) -> None:
        from PIL import Image

        strip = subprocess.run(
            [
                *("ffmpeg", "-v", "error", "-i", str(path)),
                *("-vf", f"fps={count}/3,scale=270:-2", "-frames:v", str(count)),
                *("-f", "image2pipe", "-c:v", "png", "-"),
            ],
            check=True,
            capture_output=True,
        ).stdout
        marker = b"\x89PNG\r\n\x1a\n"
        self.frames += [Image.open(io.BytesIO(marker + part)) for part in strip.split(marker)[1:]]

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c["passed"] for c in self.checks)

    def save(self) -> dict[str, Any]:
        report = {
            "scenario": self.slug,
            **_revision(),
            "passed": self.passed,
            "by_hand": self.by_hand,
            "checks": self.checks,
            "timings_s": self.timings,
            **self.evidence,
        }
        (self.out / f"{self.slug}.json").write_text(json.dumps(report, indent=2, default=str))
        self._receipt()
        self.db.close()
        return report

    def _receipt(self) -> None:
        from PIL import Image, ImageDraw, ImageFont

        font = ImageFont.truetype(FONT, 20)
        lines = [("PASS " if self.passed else "FAIL ") + self.slug, ""]
        for c in self.checks:
            mark = "ok  " if c["passed"] else "BAD "
            saw = "" if c["saw"] is None else f": {c['saw']}"
            lines += textwrap.wrap(f"{mark}{c['check']}{saw}", 96, subsequent_indent="      ")
        lines += ["", *(f"{name}: {value} s" for name, value in self.timings.items())]
        lines += textwrap.wrap(self.by_hand or "", 96)
        strip_h = max((f.height for f in self.frames), default=0)
        width = max(1100, 20 + sum(f.width + 10 for f in self.frames))
        sheet = Image.new("RGB", (width, 40 + 28 * len(lines) + strip_h), "white")
        draw = ImageDraw.Draw(sheet)
        for row, line in enumerate(lines):
            bad = line.startswith(("FAIL", "BAD"))
            draw.text((20, 20 + 28 * row), line, fill="#b00020" if bad else "#111", font=font)
        x = 20
        for frame in self.frames:
            sheet.paste(frame.convert("RGB"), (x, 20 + 28 * len(lines)))
            x += frame.width + 10
        sheet.save(self.out / f"{self.slug}.png")


def _fake(**settings: Any) -> Any:
    from app.services.fal_fake import FakeFal

    fake = FakeFal()
    for name, value in settings.items():
        setattr(fake, name, value)
    return fake


def _check_ready(run: Run, operation: Any, fake: Any = None) -> None:
    run.check("state is ready", operation.state == "ready", operation.state)
    ledger = run.ledger(operation)
    run.check("the ledger settled", ledger["status"] == "settled", ledger["settled_cost_usd"])
    run.check(
        "actual cost is on the row",
        operation.actual_usd is not None
        and float(operation.actual_usd) == ledger["settled_cost_usd"],
        operation.actual_usd,
    )
    if operation.state != "ready":
        return
    copy, original = run.stored(operation.output_path), run.stored(operation.original_path)
    run.check("both files are stored", copy.exists() and original.exists(), run.files())
    run.evidence["media"] = {"copy": str(copy), "original": str(original)}
    run.add_frames(copy)
    if fake is not None:
        run.check("fal's bytes are kept unchanged", original.read_bytes() == fake.media)


def image_regress(run: Run, _args: argparse.Namespace) -> None:
    """One OpenAI picture through code trunk has too. Never import fal code here."""
    from PIL import Image

    from app.config import settings
    from app.services.generated_media import GeneratedMediaRequest, execute_generated_media
    from app.services.generated_media_transport import OpenAIGeneratedTransport

    for name, value in {
        "ai_cost_control_enabled": True,
        "generated_images_enabled": True,
        "generated_media_live_approved": True,
        "generated_media_billing_organization": "org-fake",
        "generated_media_max_request_usd": 2.0,
        "ai_openai_monthly_budget_usd": 100,
        "ai_openai_image_budget_usd": 100,
    }.items():
        setattr(settings, name, value)
    png = io.BytesIO()
    Image.linear_gradient("L").resize((1024, 1536)).convert("RGB").save(png, "PNG")
    answer = {
        "data": [{"b64_json": base64.b64encode(png.getvalue()).decode()}],
        "usage": {
            "input_tokens": 10,
            "output_tokens": 20,
            "total_tokens": 30,
            "input_tokens_details": {"text_tokens": 10, "image_tokens": 0},
        },
    }
    calls: list[dict] = []
    openai = SimpleNamespace(
        images=SimpleNamespace(
            generate=lambda **kw: calls.append(kw) or SimpleNamespace(model_dump=lambda: answer)
        )
    )
    openai.with_options = lambda **_kw: openai
    started = time.monotonic()
    operation = execute_generated_media(
        run.db,
        owner_id=run.user.id,
        item_id=run.item.id,
        body=GeneratedMediaRequest(
            client_event_id=uuid.uuid4(), capability="image", prompt="Watercolor pitch"
        ),
        ctx=run.ctx,
        transport=OpenAIGeneratedTransport(client=openai),
    )
    run.timings["image_call"] = round(time.monotonic() - started, 3)
    run.evidence["openai_request"] = calls
    ledger = run.ledger(operation)
    run.evidence["ledger"] = ledger
    run.evidence["operation"] = {
        name: getattr(operation, name)
        for name in ("state", "capability", "failure_code", "model", "mime_type", "content_sha256")
    }
    run.check("state is ready", operation.state == "ready", operation.state)
    run.check("OpenAI was called once", len(calls) == 1, len(calls))
    run.check("the ledger settled", ledger["status"] == "settled", ledger["settled_cost_usd"])
    picture = Image.open(run.stored(operation.output_path))
    picture.thumbnail((270, 480))
    run.frames.append(picture)


def boot_ready(run: Run, args: argparse.Namespace) -> None:
    started = time.monotonic()
    operation = run.submit(None, take=args.take)
    resumed = datetime.now(UTC) - operation.created_at > timedelta(seconds=60)
    run.evidence["resumed"] = resumed
    if not run.queue:
        kind = {"queued": "poll", "unknown": "poll", "provider_complete": "admit"}
        if operation.state in kind:
            run.queue.append((kind[operation.state], operation.id, 0, 0))
    run.drain(None, real_time=True)
    if not resumed:
        run.timings["tap_to_ready"] = round(time.monotonic() - started, 1)
    operation = run.operation(operation.id)
    _check_ready(run, operation)
    run.record(operation)
    made = operation.request_metadata.get("provider_result")
    run.by_hand = (
        f"Not checked here: fal's invoice line for {operation.provider_request_id} must not be "
        f"above {operation.actual_usd} USD, the list price we booked. fal reported {made}"
    )


def fake_ready(run: Run, _args: argparse.Namespace) -> None:
    """``completed_to_ready`` at its worst: fal finishes just after a poll looked, so it counts
    one whole poll delay and then our own work."""
    from app.services.fal_fake import fake_clip

    fake = _fake(polls_before_complete=1, media=fake_clip())
    looked: list[float] = []
    fake.on_answer["status"] = lambda: looked.append(time.monotonic())
    operation = run.submit(fake.client())
    run.drain(fake.client(), real_time=True)
    span = round(time.monotonic() - looked[0], 3)
    run.timings["completed_to_ready"] = span
    operation = run.operation(operation.id)
    _check_ready(run, operation, fake)
    run.check("ready within 15 s of fal finishing", span < 15, span)
    run.check("fal saw one submit", len(fake.submits) == 1, len(fake.submits))
    run.record(operation, fake)


def double_tap(run: Run, _args: argparse.Namespace) -> None:
    fake = _fake()
    ids: list[uuid.UUID] = []
    together = threading.Barrier(2)

    def press() -> None:
        together.wait()
        ids.append(run.submit(fake.client()).id)

    taps = [threading.Thread(target=press) for _ in range(2)]
    for tap in taps:
        tap.start()
    for tap in taps:
        tap.join()
    ids.append(run.submit(fake.client()).id)
    run.drain(fake.client())
    operation = run.operation(ids[0])
    run.check("three taps found one take", len(ids) == 3 and len(set(ids)) == 1, ids)
    run.check("fal saw one submit", len(fake.submits) == 1, len(fake.submits))
    _check_ready(run, operation, fake)
    run.record(operation, fake)


def crash_after_submit(run: Run, _args: argparse.Namespace) -> None:
    """A real process submits, then dies by SIGKILL before it can ask for a poll."""
    submits = run.out / "crash-submits.log"
    submits.unlink(missing_ok=True)
    child = subprocess.run(
        [
            *(sys.executable, "-m", "app.cli.verify_cutaways", "--out", str(run.out)),
            *("--crash-child", str(run.user.id), str(run.item.id), str(submits)),
        ],
        capture_output=True,
        text=True,
    )
    run.check("the worker was killed", child.returncode == -signal.SIGKILL, child.returncode)
    operation = _only_operation(run)
    run.evidence["after_crash"] = {
        "state": operation.state,
        "provider_request_id": operation.provider_request_id,
    }
    run.check("the row kept fal's request id", operation.state == "queued", operation.state)
    from app.services import fal_video_jobs as jobs

    run.take_over_queue(jobs)
    fake = _fake(on_answer={"submit": lambda: submits.open("a").write("resent\n")})
    run.reconcile(minutes=10)
    run.drain(fake.client())
    finished = run.operation(operation.id)
    run.check(
        "reconcile finished the same request",
        finished.provider_request_id == operation.provider_request_id,
        finished.provider_request_id,
    )
    lines = submits.read_text().splitlines()
    run.check("fal saw one submit", len(lines) == 1, lines)
    _check_ready(run, finished, fake)
    run.record(finished, fake)


def crash_child(args: argparse.Namespace) -> None:
    from sqlalchemy.orm import Session

    from app.agents._runtime import RunContext
    from app.database import sync_engine
    from app.services import fal_video_jobs as jobs

    user_id, item_id, log = args.crash_child
    jobs.enqueue_poll = lambda *_a, **_k: os.kill(os.getpid(), signal.SIGKILL)
    fake = _fake(on_answer={"submit": lambda: Path(log).open("a").write("submit\n")})
    with Session(sync_engine, expire_on_commit=False) as db:
        jobs.submit_video_job(
            db,
            owner_id=uuid.UUID(user_id),
            item_id=uuid.UUID(item_id),
            take_key="take-1",
            model=MODEL,
            payload=BOOT,
            approved_digest=jobs.quote_video_job(MODEL, BOOT).approved_digest,
            ctx=RunContext(
                creator_id=user_id,
                usage_purpose="manual_qa",
                test_run_id=f"{RUN_PREFIX}crash",
                estimated_max_cost_usd=1.0,
                reservation_approved=True,
            ),
            client=fake.client(),
        )


def lost_response(run: Run, _args: argparse.Namespace) -> None:
    fake = _fake(submit_behaviour="drop_response")
    operation = run.submit(fake.client())
    again = run.submit(fake.client())
    for minutes in (10, 60):
        run.reconcile(minutes)
    run.drain(fake.client())
    operation = run.operation(operation.id)
    ledger = run.ledger(operation)
    run.check("state is unknown", operation.state == "unknown", operation.state)
    run.check("a second tap found the same take", again.id == operation.id)
    run.check("fal saw no resend", len(fake.submits) == 1, len(fake.submits))
    run.check("the estimate stays counted", ledger["status"] == "unknown", ledger["status"])
    run.record(operation, fake)


def cancel(run: Run, _args: argparse.Namespace) -> None:
    from app.services import fal_video_jobs as jobs

    fake = _fake()
    operation = run.submit(fake.client())
    jobs.cancel_video_job(
        run.db,
        operation.id,
        owner_id=run.user.id,
        item_id=run.item.id,
        client=fake.client(),
    )
    run.drain(fake.client())
    operation = run.operation(operation.id)
    ledger = run.ledger(operation)
    run.check("state is cancelled", operation.state == "cancelled", operation.state)
    run.check("the reservation is released", ledger["status"] == "released", ledger["status"])
    run.check("nothing was downloaded", fake.seen("download") == 0 and not run.files())
    run.record(operation, fake)


def budget_out(run: Run, _args: argparse.Namespace) -> None:
    from app.config import settings

    fake = _fake()
    before = settings.ai_fal_monthly_budget_usd
    settings.ai_fal_monthly_budget_usd = 0.01
    try:
        operation = run.submit(fake.client())
    finally:
        settings.ai_fal_monthly_budget_usd = before
    operation = run.operation(operation.id)
    refusal = operation.request_metadata.get("ledger_refusal") or {}
    run.check("state is failed", operation.state == "failed", operation.state)
    run.check(
        "the reason is budget_unavailable",
        operation.failure_code == "budget_unavailable",
        operation.failure_code,
    )
    run.check("the fal budget refused it", refusal.get("scope") == "provider:fal", refusal)
    run.check("fal was never contacted", not fake.requests, len(fake.requests))
    run.record(operation, fake)


def unpriced(run: Run, _args: argparse.Namespace) -> None:
    from app.services import fal_video_jobs as jobs

    fake = _fake()
    requests = {
        "image-to-video without frames": ("alibaba/happy-wan/image-to-video", BOOT),
        "another resolution": (MODEL, {**BOOT, "resolution": "1080p"}),
        "no duration": (MODEL, {k: v for k, v in BOOT.items() if k != "duration"}),
    }
    for name, (model, payload) in requests.items():
        code = None
        try:
            jobs.submit_video_job(
                run.db,
                owner_id=run.user.id,
                item_id=run.item.id,
                take_key=name,
                model=model,
                payload=payload,
                approved_digest="0" * 64,
                ctx=run.ctx,
                client=fake.client(),
            )
        except jobs.VideoJobRefused as exc:
            code = exc.code
        run.db.rollback()
        run.check(f"{name} is refused", code == "unpriced", code)
    run.check("no take was recorded", _only_operation(run) is None)
    run.check("fal was never contacted", not fake.requests, len(fake.requests))


def cross_account(run: Run, _args: argparse.Namespace) -> None:
    from fastapi.testclient import TestClient

    from app.auth import get_current_user, is_native_client, kria_client_protocol
    from app.main import app

    fake = _fake()
    operation = run.submit(fake.client())
    run.drain(fake.client())
    stranger = Run("stranger", run.out)
    client = TestClient(app)
    app.dependency_overrides[is_native_client] = lambda: True
    app.dependency_overrides[kria_client_protocol] = lambda: 99
    answers = {}
    for who, user, item in (
        ("owner", run.user, run.item),
        ("stranger, owner's edit", stranger.user, run.item),
        ("stranger, own edit", stranger.user, stranger.item),
    ):
        app.dependency_overrides[get_current_user] = lambda user=user: user
        answers[who] = client.get(f"/plan-items/{item.id}/generated-media/{operation.id}")
    app.dependency_overrides.clear()
    admin = client.get(
        f"/admin/generated-media/{operation.id}", headers={"X-Admin-Token": "verify-cutaways"}
    )
    stranger.db.close()
    run.evidence["answers"] = {who: [a.status_code, a.text[:200]] for who, a in answers.items()}
    run.evidence["admin"] = admin.json()
    # Apps from before cutaways use this route and cannot read a take, so it has none for anyone.
    for who, answer in answers.items():
        run.check(f"{who}: 404", answer.status_code == 404, answer.status_code)
        run.check(f"{who}: no link or bytes", "http" not in answer.text, answer.text)
    operation = run.operation(operation.id)
    run.check("the admin view reads it", admin.json().get("state") == "ready", admin.status_code)
    run.check(
        "the admin view has no link or storage path",
        not any(s in admin.text for s in ("http", operation.output_path, operation.original_path)),
    )
    run.record(operation, fake)


def malformed(run: Run, _args: argparse.Namespace) -> None:
    from app.services.fal_fake import fake_clip, truncated_clip

    fake = _fake(media=truncated_clip(fake_clip()))
    operation = run.submit(fake.client())
    run.drain(fake.client())
    operation = run.operation(operation.id)
    ledger = run.ledger(operation)
    run.check("state is failed", operation.state == "failed", operation.state)
    run.check(
        "the reason is malformed_output",
        operation.failure_code == "malformed_output",
        operation.failure_code,
    )
    run.check("nothing is stored", not run.files() and not operation.pending_content, run.files())
    run.check(
        "the reservation settled at the charge",
        ledger["status"] == "settled" and ledger["settled_cost_usd"] == 0.42,
        ledger["settled_cost_usd"],
    )
    run.record(operation, fake)


def _only_operation(run: Run) -> Any:
    from sqlalchemy import select

    from app.models import GeneratedMediaOperation

    run.db.rollback()
    return run.db.scalar(
        select(GeneratedMediaOperation).where(GeneratedMediaOperation.user_id == run.user.id)
    )


# ── Placement on a real draft (KRI-1817) ──────────────────────────────────────


@contextlib.contextmanager
def _cutaway_edit(run: Run, start: Callable[[Any], Any] | None = None) -> Any:
    """A finished Talking edit with a pause cut, a fake fal and the real creator routes."""
    import pytest

    from tests.kria import cutaway_chain

    with pytest.MonkeyPatch.context() as patch:
        world = (start or cutaway_chain.start)(patch)
        world.patch = patch
        try:
            yield world
            run.evidence["edit"] = _edit_state(world.edit)
            run.evidence["fal_submits"] = len(world.fake.submits)
            run.evidence["ledger_rows"] = world.ledger()
        finally:
            cutaway_chain.finish(world)


def _forget_async_connections() -> None:
    """They belong to the event loop of an earlier request."""
    from app.database import engine

    engine.sync_engine.dispose(close=False)


def _edit_state(edit: Any) -> dict[str, Any]:
    from app.database import sync_session
    from app.services import scene_placement
    from app.services.scene_set_backend import load_take

    with sync_session() as db:
        ed = scene_placement.editable(db, edit.user_id, edit.item_id, lock=False)
        shown = scene_placement.projected(db, ed).projected
        take = load_take(db, edit.user_id, edit.item_id)
        said = [
            (w["text"], *map(take.clock.to_video, (w["start_s"], w["end_s"]))) for w in take.words
        ]
    return {
        "length_s": take.take_s,
        "words": [[text, round(a, 3), round(b, 3)] for text, a, b in said],
        "captions": [
            [c["text"], c["start_s"], c["end_s"]] for c in shown.get("caption_cues") or []
        ],
        "cards": [
            [c["display_mode"], c["start_s"], c["end_s"], c["src_gcs_path"].rsplit("/", 2)[-2:]]
            for c in shown.get("media_overlays") or []
        ],
        "sounds": [[s["at_s"], s.get("gain", 1.0)] for s in shown.get("sound_effects") or []],
    }


def _draw_edit(run: Run, edit: Any, title: str) -> None:
    """The edit's words, captions and cards against the video's seconds."""
    from PIL import Image, ImageDraw, ImageFont

    state = _edit_state(edit)
    font = ImageFont.truetype(FONT, 13)
    scale, left = 92, 80
    sheet = Image.new("RGB", (left + int(state["length_s"] * scale) + 20, 190), "white")
    draw = ImageDraw.Draw(sheet)
    draw.text((8, 6), title, fill="#111", font=font)

    def row(y: int, name: str, bars: list[tuple[str, float, float, str]]) -> None:
        draw.text((8, y + 6), name, fill="#555", font=font)
        for text, start, end, color in bars:
            box = (left + start * scale, y, left + end * scale - 1, y + 28)
            draw.rectangle(box, fill=color, outline="#999")
            fits = max(1, int((end - start) * scale / 7))
            draw.text((box[0] + 3, y + 6), text[:fits], fill="#111", font=font)

    row(34, "words", [(t, a, b, "#eef2f5") for t, a, b in state["words"]])
    row(74, "captions", [(t, a, b, "#fff4cc") for t, a, b in state["captions"]])
    colors = {"fullscreen": "#bfe3a8", "pip": "#d7d0f0"}
    row(114, "cards", [(m, a, b, colors.get(m, "#ddd")) for m, a, b, _ in state["cards"]])
    for at, gain in state["sounds"]:
        x = left + at * scale
        draw.line((x, 108, x, 146), fill="#c2410c" if gain else "#aaa", width=3)
        draw.text((x + 5, 143), "cue" if gain else "cue, muted", fill="#c2410c", font=font)
    for second in range(int(state["length_s"]) + 1):
        draw.text((left + second * scale, 156), f"{second}s", fill="#777", font=font)
    run.frames.append(sheet)


def _add_take_frames(run: Run, world: Any) -> None:
    from app import storage

    for number, take in enumerate(world.operations()):
        if take.output_path:
            local = run.out / f"{run.slug}-take-{number + 1}.mp4"
            storage.download_generation_to_file(
                take.output_path, str(local), generation=take.output_generation
            )
            run.add_frames(local, count=2)


def _finish(run: Run, world: Any, title: str) -> None:
    _draw_edit(run, world.edit, title)
    _add_take_frames(run, world)


def scene_regress(run: Run, _args: argparse.Namespace) -> None:
    """One generated scene, made and placed. Trunk has all of this code: run it there too."""
    import asyncio

    import pytest

    from app.config import settings
    from app.database import engine
    from app.kria import scene_backend, scene_set
    from app.services.client_protocol import clear_request_context
    from app.services.scene_set_open import open_server_set
    from tests.kria import scene_set_chain as chain

    async def make(edit: Any) -> Any:
        chain.video_made(edit)
        open_server_set(edit.thread_id)
        set_id = scene_set.server_set_id(edit.thread_id, chain.GENERATION)
        ideas = (await chain.open_set(edit, set_id)).scenes
        scene_id = ideas[2].id
        await chain.pick(edit, set_id, picks=[(uuid.UUID(scene_id), None)])
        await chain.make(edit, set_id, scene_id)
        chain.render_pending(edit)
        started = time.monotonic()
        view = await chain.make(edit, set_id, scene_id)
        run.timings["ready_to_draft"] = round(time.monotonic() - started, 4)
        await engine.dispose()
        return next(s for s in view.scenes if s.id == scene_id)

    _forget_async_connections()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "ai_cost_control_enabled", False)
        edit = chain.seed(patch)
        scene = asyncio.run(make(edit))
        cards = chain.scene_cards(edit)
        run.check("the scene is ready and placed", bool(scene.placement_id), scene.state)
        windows = [[c["start_s"], c["end_s"]] for c in cards]
        run.check("one card over its words", windows == [[9.8, 12.8]], windows)
        run.evidence["edit"] = _edit_state(edit)
        run.evidence["saved"] = chain.save_plays(edit)
        run.check("a Save plays it", [9.8, 12.8] in run.evidence["saved"]["windows"])
        _draw_edit(run, edit, "a generated scene")
    scene_backend.register_backend(None)
    clear_request_context()


def _check_captions_and_voice(run: Run, before: Any, after: Any) -> None:
    """A Save rounds caption times to the millisecond."""

    def captions(recipe: Any) -> list[dict[str, Any]]:
        return [
            {**c.model_dump(), "start": round(c.start, 3), "end": round(c.end, 3)}
            for c in recipe.text_layers
        ]

    same = bool(after.text_layers) and captions(after) == captions(before)
    run.check("the captions are unchanged", same, len(after.text_layers))
    others = [[t for t in r.tracks if t.id != "subtitled-fullscreen"] for r in (before, after)]
    run.check("every other track is unchanged", others[0] == others[1])
    run.check("her voice sounds as before", before.audio == after.audio)


def talking_en(run: Run, _args: argparse.Namespace) -> None:
    with _cutaway_edit(run) as world:
        before = world.saved_recipe()
        offer = world.quote()
        run.evidence["quote"] = offer
        card = world.tap(offer)
        world.work()
        started = time.monotonic()
        card = world.ok(f"/{card['cutaway_id']}/poll")
        run.timings["ready_to_draft"] = round(time.monotonic() - started, 4)
        run.evidence["cutaway"] = card
        words = {text: (a, b) for text, a, b in _edit_state(world.edit)["words"]}
        run.check(
            "the card starts with the quoted words",
            card["start_s"] == words["I"][0],
            card["start_s"],
        )
        run.check("it covers them to the end", card["end_s"] >= words["goals"][1], card["end_s"])
        run.check("one second was cut before them", card["start_s"] == 8.8, card["start_s"])
        run.check("fal saw one submit", len(world.fake.submits) == 1)
        recipe = world.saved_recipe()
        windows = world.full_screen(recipe)
        run.check("a Save plays it", [card["start_s"], card["end_s"]] in windows, windows)
        _check_captions_and_voice(run, before, recipe)
        _finish(run, world, "English Talking edit, one second cut at 6.1 s")


def voiceover_tr(run: Run, _args: argparse.Namespace) -> None:
    with _cutaway_edit(run) as world:
        from tests.kria import cutaway_chain, scene_change_chain

        cutaway_chain.make_it_a_voiceover(world, world.patch, cutaway_chain.TURKISH)
        scene_change_chain.set_language(world.edit, "tr")
        before = world.saved_recipe()
        card = world.make(cutaway_chain.TURKISH_QUOTE)
        run.evidence["cutaway"] = card
        said = _edit_state(world.edit)["words"]
        quoted = cutaway_chain.TURKISH_QUOTE.split()
        runs = [said[at : at + len(quoted)] for at in range(len(said))]
        words = next(r for r in runs if [w.strip(".") for w, _, _ in r] == quoted)
        run.evidence["quoted_words"] = words
        start, end = words[0][1], words[-1][2]
        wanted = [start, round(start + min(max(end - start, 2.0), 3.0), 3)]
        window = [card["start_s"], card["end_s"]]
        run.check("the card covers the quoted words, up to 3 s", window == wanted, window)
        after = world.saved_recipe()
        windows = world.full_screen(after)
        run.check("a Save plays it", [card["start_s"], card["end_s"]] in windows, windows)
        _check_captions_and_voice(run, before, after)
        refusal = world.call("/quote", {"quote": "böyle bir söz yok"}).json()["detail"]
        run.check("a refusal is in Turkish", "geçmiyor" in refusal["message"], refusal)
        _finish(run, world, "Turkish Voiceover edit")


def stale_digest(run: Run, _args: argparse.Namespace) -> None:
    with _cutaway_edit(run) as world:
        from tests.kria import scene_set_chain as chain

        offer = world.quote()
        chain.pin_cut(world.edit, [(0.0, 2.5), (3.0, 6.1), (7.1, chain.TAKE_S)])
        code = world.refused("", {"quote": offer["quote"], "digest": offer["digest"]})
        run.check("a stale approval is refused", code == "quote_changed", code)
        run.check("fal was never contacted", not world.fake.requests, len(world.fake.requests))
        run.check("no take was recorded", not world.operations())
        _finish(run, world, "the edit was cut again after the quote")


def alt_take(run: Run, _args: argparse.Namespace) -> None:
    with _cutaway_edit(run) as world:
        first = world.make()
        second = world.another(first["cutaway_id"])
        run.evidence["cutaway"] = second
        one, two = second["takes"]
        run.check("the second take shows", second["active_take_id"] == two["take_id"])
        run.check("the first can be chosen", one["can_choose"], one["state"])
        run.check("it is the same card", second["card_id"] == first["card_id"])
        run.check("fal saw two submits", len(world.fake.submits) == 2, len(world.fake.submits))
        _finish(run, world, "after another take")


def restore_take(run: Run, _args: argparse.Namespace) -> None:
    with _cutaway_edit(run) as world:
        first = world.make()
        second = world.another(first["cutaway_id"])
        one = second["takes"][0]["take_id"]
        asked = len(world.fake.requests)
        card = world.ok(f"/{first['cutaway_id']}/takes/{one}/choose")
        run.evidence["cutaway"] = card
        run.check("the first take shows again", card["active_take_id"] == one)
        same = [card["start_s"], card["end_s"]] == [first["start_s"], first["end_s"]]
        run.check("in the same window", same, [card["start_s"], card["end_s"]])
        run.check("fal was not contacted", len(world.fake.requests) == asked)
        _finish(run, world, "after choosing the first take")


def undo(run: Run, _args: argparse.Namespace) -> None:
    with _cutaway_edit(run) as world:
        second = world.another(world.make()["cutaway_id"])
        card, steps = second, 0
        while card["undo_change_id"]:
            path = f"/{card['cutaway_id']}/changes/{card['undo_change_id']}/undo"
            card, steps = world.ok(path), steps + 1
        run.evidence["cutaway"] = card
        run.check("two undos empty the edit", steps == 2 and not world.cards(), steps)
        run.check("both takes stay in Visuals", len(world.visuals()) == 2, len(world.visuals()))
        polled = world.ok(f"/{card['cutaway_id']}/poll")
        run.check("a poll does not bring it back", polled["card_id"] is None)
        _finish(run, world, "after undoing both changes")


def needs_review(run: Run, _args: argparse.Namespace) -> None:
    with _cutaway_edit(run) as world:
        from tests.kria import scene_set_chain as chain

        world.make()
        cues = chain.cues(chain.cut_clock())
        for cue in cues:
            cue["text"] = cue["text"].replace("12 goals", "14 goals")
        world.set_variant(caption_cues=cues)
        card = world.every_cutaway()[0]
        run.evidence["cutaway"] = card
        run.check("the cutaway needs review", card["needs_review"])
        run.check("the card is still there", len(world.cards()) == 1)
        run.check("fal saw one submit", len(world.fake.submits) == 1, len(world.fake.submits))
        _finish(run, world, 'the caption now says "14 goals"')


def no_room(run: Run, _args: argparse.Namespace) -> None:
    with _cutaway_edit(run) as world:
        before, plays = _edit_state(world.edit), world.saved_recipe()
        answer = world.call("/quote", {"quote": "See you next week"})
        run.evidence["refusal"] = answer.json()["detail"]
        refusal = run.evidence["refusal"]
        run.check("it is refused", (answer.status_code, refusal["code"]) == (409, "no_room"))
        told = (
            "Another card, scene or clip is too close. Move it, take it out, or pick other words."
        )
        run.check("the sentence says what to do", refusal["message"] == told, refusal["message"])
        run.check("the edit is unchanged", _edit_state(world.edit) == before)
        after = world.saved_recipe()
        windows = world.full_screen(after)
        run.check("the edit still plays as before", after == plays and [17.0, 18.5] in windows)
        run.check("fal was never contacted", not world.fake.requests)
        _finish(run, world, '"See you next week" is under a full-screen card')


def not_a_scene(run: Run, _args: argparse.Namespace) -> None:
    import asyncio

    from fastapi import HTTPException

    with _cutaway_edit(run) as world:
        from app.database import engine
        from app.routes import scene_sets
        from tests.kria import scene_set_chain as chain

        card = world.make()
        take = card["takes"][0]["take_id"]
        body = scene_sets.SceneChangeBody(kind="prompt", operation_id=take, prompt="Another boot")

        async def ask(handler: Any, *args: Any) -> Any:
            try:
                return await chain.call(world.edit, handler, card["card_id"], *args)
            except HTTPException as exc:
                return [exc.status_code, exc.detail]
            finally:
                await engine.dispose()

        asks = {
            "source": (scene_sets.scene_card_source,),
            "words": (scene_sets.scene_words,),
            "prompt change": (scene_sets.change_scene, uuid.uuid4(), body),
        }
        _forget_async_connections()
        for name, call in asks.items():
            status, detail = asyncio.run(ask(*call))
            run.check(f"{name}: 409 not_a_scene", (status, detail["code"]) == (409, "not_a_scene"))
            run.evidence[name] = detail
        run.check("fal saw one submit", len(world.fake.submits) == 1)
        _finish(run, world, "a generated clip is not a scene")


# Request KRI-1826: the phrase takes 2.1 s, then she smiles for a second and a half.
GRASS_WORDS = "beyninin içinde ot olması"
GRASS_SAID = [
    (0.0, 2.4, "Herkese selam, bugün konu futbol."),
    (2.6, 6.0, "Bu ay üst üste üç maç kazandık."),
    (7.1, 9.5, "Hocamız bana hep şunu söyler."),
    (9.8, 11.9, "Beyninin içinde ot olması."),
    (13.4, 16.8, "Pazartesi, çarşamba ve cuma antrenman var."),
    (17.0, 19.0, "Haftaya görüşürüz."),
]


def punchline_tr(run: Run, _args: argparse.Namespace) -> None:
    """A joke clip that ends as she reacts, and every way back to her."""
    from app.agents.punchline_idea import PunchlineIdeaOutput, joke_prompt
    from tests.fixtures.fake_fal import fake_clip
    from tests.kria import cutaway_chain
    from tests.kria.scene_set_chain import TAKE_S, transcript

    idea = PunchlineIdeaOutput(
        object="üzeri çimle kaplı minik bir beyin heykeli",
        action="çimler hızla uzayıp gürleşiyor",
        object_en="a little brain sculpture covered in grass",
        action_en="fresh grass blades sprout upwards",
    )

    def begin(patch: Any) -> Any:
        return cutaway_chain.start_joke(patch, fake_clip(duration_s=2), idea, GRASS_SAID)

    with _cutaway_edit(run, begin) as world:
        proposed = world.ok("/ideas", {"quote": GRASS_WORDS})
        run.evidence["idea"] = proposed
        early = world.refused("/quote", {"idea_id": proposed["idea_id"]})
        run.check("no price before she approves the idea", early == "idea_not_approved", early)
        card = world.make_joke(GRASS_WORDS)
        run.evidence["cutaway"] = card
        joke = card["punchline"]
        words = {text.strip(".").lower(): (a, b) for text, a, b in _edit_state(world.edit)["words"]}
        setup, reaction = words["beyninin"][0], words["olması"][1]
        run.check("the reaction is the pause after the phrase", joke["basis"] == "pause")
        run.check("the clip takes 2 s", abs(card["end_s"] - card["start_s"] - 2.0) < 0.002)
        run.check("it ends at the reaction", abs(card["end_s"] - reaction) < 0.002, card["end_s"])
        run.check("it never plays before the setup", card["start_s"] >= setup, card["start_s"])
        sent = world.fake.submits[0]["payload"]["prompt"]
        run.check(
            "the approved idea is what fal got", sent == joke_prompt(idea.object_en, idea.action_en)
        )

        card = world.add_cue(card)
        recipe, _ = world.save()
        media = world.joke_media(recipe)
        run.evidence["media"] = media
        run.check("a Save plays it", len(media) == 1, media)
        run.check(
            "nothing covers her at the reaction", not _covered(world, recipe, reaction + 0.05)
        )
        _draw_edit(run, world.edit, "A 2 s joke clip with its cue; she is back at the reaction")

        rows = world.projected()
        cues = [dict(c) for c in rows["caption_cues"]]
        at = next(i for i, c in enumerate(cues) if "ot olması" in c["text"])
        cues[at] = {**cues[at], "text": "Beyninde OT olması!", "words": None}
        muted = [{**s, "gain": 0.0} for s in rows["sound_effects"]]
        recipe, _ = world.save(
            media_overlays=rows["media_overlays"], sound_effects=muted, caption_cues=cues
        )
        run.check("caption edit and muted cue keep the media", world.joke_media(recipe) == media)
        reopened = world.projected()
        texts = [c["text"] for c in reopened["caption_cues"]]
        run.check("the new caption is there when reopened", "Beyninde OT olması!" in texts)
        recipe, _ = world.save()
        run.check("so does a Save after reopening", world.joke_media(recipe) == media)
        run.check("no new review is asked for", not world.poll(card)["needs_review"])
        _draw_edit(run, world.edit, "Caption edited and cue muted, reopened")

        path = f"/ideas/{joke['idea_id']}"
        take = f"/{card['cutaway_id']}/takes/{card['takes'][0]['take_id']}/choose"

        def falls_back(why: str, **sections: Any) -> None:
            voice = _her_voice(world.pinned())
            recipe, saved = world.save(**sections)
            after = world.poll(card)
            shown = after["punchline"]
            gone = not world.joke_media(recipe) and not saved["sound_effects"]
            run.check(f"{why}: the speaker is back", gone and shown["shows"] == "speaker")
            run.check(f"{why}: says why", shown["reason"] == why, shown["reason"])
            run.check(f"{why}: the paid take is kept", after["takes"][0]["state"] == "ready")
            run.check(f"{why}: her voice sounds as before", _her_voice(recipe) == voice)
            _draw_edit(run, world.edit, f"Back to the speaker: {why}")

        held = world.posted()
        world.ok(f"{path}/reject")
        falls_back("idea_rejected", **held)
        world.ok(f"{path}/approve")
        world.ok(take)
        held = world.posted()
        world.cut(
            [(0.0, 6.1), (7.1, 9.9), (10.5, 10.75), (11.0, 11.1), (11.6, 11.7), (12.0, TAKE_S)]
        )
        falls_back("too_short", **held)
        world.cut(cutaway_chain.KEEP)
        world.ok(take)
        held = world.posted()
        said = [{**w, "text": "gül"} if w["text"] == "ot" else w for w in transcript(GRASS_SAID)]
        world.set_variant(overlay_transcript=said)
        falls_back("words_changed", **held)
        run.check("fal saw one submit", len(world.fake.submits) == 1)
        _stack_frames(run)
        _add_take_frames(run, world)


def _her_voice(recipe: Any) -> tuple[Any, ...]:
    """What plays of her recording, and how loud."""
    (track,) = [t for t in recipe.tracks if t.id == "subtitled"]
    clips = [(c.source_start, c.source_duration, c.timeline_start, c.volume) for c in track.clips]
    return recipe.audio, clips


def _stack_frames(run: Run) -> None:
    """The timelines under each other, so the same second lines up."""
    from PIL import Image

    height = sum(f.height for f in run.frames)
    sheet = Image.new("RGB", (max(f.width for f in run.frames), height), "white")
    y = 0
    for frame in run.frames:
        sheet.paste(frame, (0, y))
        y += frame.height
    run.frames[:] = [sheet]


def _covered(world: Any, recipe: Any, second: float) -> bool:
    return any(a <= second < b for a, b in world.full_screen(recipe))


SCENARIOS: dict[str, Callable[[Run, argparse.Namespace], None]] = {
    "image-regress": image_regress,
    "boot-ready": boot_ready,
    "double-tap": double_tap,
    "crash-after-submit": crash_after_submit,
    "lost-response": lost_response,
    "cancel": cancel,
    "budget-out": budget_out,
    "unpriced": unpriced,
    "cross-account": cross_account,
    "malformed": malformed,
    "fake-ready": fake_ready,
    "scene-regress": scene_regress,
    "talking-en": talking_en,
    "voiceover-tr": voiceover_tr,
    "stale-digest": stale_digest,
    "alt-take": alt_take,
    "restore-take": restore_take,
    "undo": undo,
    "needs-review": needs_review,
    "no-room": no_room,
    "not-a-scene": not_a_scene,
    "punchline-tr": punchline_tr,
}
LIVE = "boot-ready"


def compare(trunk: Path, head: Path) -> int:
    """Two image-regress evidence files, apart from what differs on every run."""
    a, b = (json.loads(path.read_text()) for path in (trunk, head))
    same = a["passed"] and b["passed"]
    if a["commit"] == b["commit"]:
        same = False
        print(f"both files come from {a['commit']}")
    if a["openai_request"] != b["openai_request"]:
        same = False
        print("differs openai_request")
    for part in ("operation", "ledger"):
        for key in sorted(a[part].keys() | b[part].keys()):
            left, right = a[part].get(key), b[part].get(key)
            if left != right:
                same = False
                print(f"differs {part}.{key}: {left!r} at trunk, {right!r} at head")
    print(f"{'PASS' if same else 'FAIL'} image-regress is the same at trunk and head")
    for name, path, report in (("trunk", trunk, a), ("head", head, b)):
        print(f"{name}: {report['timings_s']} ({path})")
    return 0 if same else 1


def _revision() -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], capture_output=True, text=True).stdout.strip()

    return {"commit": git("rev-parse", "HEAD"), "uncommitted": git("status", "--short")}


def _clear_fake_spend() -> None:
    """With the takes it paid for: a take an aborted run left would break the next sweep."""
    from sqlalchemy import text

    from app.database import sync_engine

    runs = {"runs": f"{RUN_PREFIX}%"}
    spend = "FROM ai_cost_reservations WHERE test_run_id LIKE :runs"
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM generated_media_operations "
                f"WHERE reservation_id IN (SELECT id {spend})"
            ),
            runs,
        )
        conn.execute(text(f"DELETE {spend}"), runs)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path(".cutaway-verify"))
    parser.add_argument("--scenario", action="append", choices=["all", *SCENARIOS])
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--live-fal", action="store_true", help=f"spend real money: {LIVE} only")
    parser.add_argument("--take", default="boot-09", help=f"take key for {LIVE}")
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("TRUNK", "HEAD"))
    parser.add_argument("--crash-child", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.compare:
        return compare(*args.compare)
    asked = args.scenario or ["all"]
    names = [n for n in SCENARIOS if n != LIVE] if "all" in asked else asked
    if args.live_fal != (names == [LIVE]):
        parser.error(f"--live-fal goes with --scenario {LIVE} alone")
    if args.live_fal and args.repeat != 1:
        parser.error("a live scenario runs once")
    args.out.mkdir(parents=True, exist_ok=True)
    configure(args)
    if args.crash_child:
        crash_child(args)
        return 1
    lock = hold_database()
    if not args.live_fal:
        _clear_fake_spend()
    reports = []
    for name in names:
        samples: dict[str, list[float]] = {}
        for _ in range(args.repeat):
            run = Run(name, args.out, live=args.live_fal)
            try:
                SCENARIOS[name](run, args)
            except Exception as exc:  # noqa: BLE001 - a crash is a failed scenario, with evidence
                run.check("the scenario ran to its end", False, f"{type(exc).__name__}: {exc}")
            report = run.save()
            for key, value in run.timings.items():
                samples.setdefault(key, []).append(value)
            kept = ("scenario", "passed", "by_hand", "checks", "timings_s")
            reports.append({k: report[k] for k in kept})
            print(f"{'PASS' if report['passed'] else 'FAIL'} {name} {run.timings or ''}")
            for c in report["checks"]:
                if not c["passed"]:
                    print(f"  BAD {c['check']}: {c['saw']}")
            if run.by_hand:
                print(f"  {run.by_hand}")
        for key, values in samples.items():
            if len(values) > 1:
                deciles = statistics.quantiles(values, n=10, method="inclusive")
                reports[-1][key] = {"p50": deciles[4], "p90": deciles[8], "samples": values}
                print(f"  {key}: p50 {deciles[4]:.3f} s, p90 {deciles[8]:.3f} s")
    lock.close()
    summary = {
        "passed": all(r["passed"] for r in reports),
        **_revision(),
        "live_fal": args.live_fal,
        "scenarios": reports,
    }
    (args.out / "report.json").write_text(json.dumps(summary, indent=2, default=str))
    print(f"{'PASS' if summary['passed'] else 'FAIL'} report: {args.out / 'report.json'}")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
