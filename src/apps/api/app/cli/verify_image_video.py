"""CLI: drive image-to-video from a saved join end to end and save what happened (KRI-1818).

    cd src/apps/api
    .venv/bin/python -m app.cli.verify_image_video --out /tmp/image-video --scenario all

The sibling of `verify_cutaways`, on its harness: real services, ledger, storage code and scratch
Postgres, with a fake fal behind the real transport. It never spends money and has no live mode.
Each scenario films two sources, picks a frame of each, saves the join and buys its take. It writes
``<slug>.json`` and ``<slug>.png`` (pictures of the stored copy); ``report.json`` sums them up. Exit
1 when a check fails.
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import uuid
from functools import partial
from pathlib import Path
from typing import Any

from app.cli.verify_cutaways import (
    Run,
    _check_ready,
    _clear_fake_spend,
    _fake,
    _revision,
    configure,
    hold_database,
)

ASK = {"prompt": "Travel from the first picture into the second. One continuous shot."}


class Stage:
    """One post with two filmed sources and a saved join between them."""

    def __init__(self, run: Run, *, wide: bool = False) -> None:
        from app.services import fal_video_jobs as jobs
        from app.services.effect_joins import EffectJoinStore

        run.take_over_queue(jobs)
        self.run, self.seconds = run, 3 if wide else 2
        folder = run.out / "sources" / uuid.uuid4().hex
        folder.mkdir(parents=True)
        size = "1280x720" if wide else "720x1280"
        self.store, self.join_id = EffectJoinStore(out_dir=folder), uuid.uuid4()
        for name, source in (
            ("a", f"testsrc=size={size}:rate=30:duration=1"),
            ("b", f"mandelbrot=size={size}:rate=30:end_pts=30"),
        ):
            path = folder / f"{name}.mp4"
            subprocess.run(
                [
                    *("ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, "-t", "1"),
                    *("-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p", str(path)),
                ],
                check=True,
                timeout=60,
            )
            self.store.add_source(
                name, path=path, revision="r1", source_start_s=0.0, source_end_s=1.0
            )
        self.store.create_join(
            str(self.join_id),
            start_source_id="a",
            end_source_id="b",
            start_pts_s=0.8,
            end_pts_s=0.2,
            target_aspect=16 / 9 if wide else 9 / 16,
        )
        self.saved = None
        self.save()

    @property
    def where(self) -> dict[str, Any]:
        return {"owner_id": self.run.user.id, "item_id": self.run.item.id}

    def save(self) -> None:
        from app.services import saved_joins

        self.saved = saved_joins.save_join(
            self.run.db,
            **self.where,
            join=self.store.get_join(str(self.join_id)),
            expected_version=self.saved and self.saved.version,
        )

    def quote(self) -> Any:
        from app.services import saved_joins

        return saved_joins.quote_join_take(self.saved, seconds=self.seconds, **ASK)

    def submit(self, fake: Any, take: str = "take-1") -> Any:
        from app.services import saved_joins

        operation = saved_joins.submit_join_take(
            self.run.db,
            **self.where,
            join_id=self.join_id,
            version=self.saved.version,
            take_key=take,
            seconds=self.seconds,
            approved_digest=self.quote().approved_digest,
            ctx=self.run.ctx,
            client=fake.client(),
            **ASK,
        )
        return self.run.operation(operation.id)

    def finish(self, fake: Any, operation: Any) -> Any:
        self.run.drain(fake.client())
        return self.run.operation(operation.id)

    def accept(self, operation: Any, *, chosen: bool = False) -> Any:
        from app.services import saved_joins

        decision = saved_joins.accept_join_take(
            self.run.db,
            **self.where,
            join_id=self.join_id,
            operation_id=operation.id,
            chosen=chosen,
        )
        self.saved = saved_joins.load_join(self.run.db, **self.where, join_id=self.join_id)
        return decision

    def refusal(self, fake: Any) -> str | None:
        from app.services.fal_video_jobs import VideoJobRefused
        from app.services.saved_joins import JoinRefused

        try:
            self.submit(fake)
        except (VideoJobRefused, JoinRefused) as exc:
            self.run.db.rollback()
            return exc.code
        return None

    def check_ends(self, operation: Any) -> None:
        """The stored copy, not fal's file: it is what a join is judged on."""
        from PIL import Image, ImageChops, ImageStat

        copy = self.run.stored(operation.output_path)
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(copy), "-f", "image2pipe", "-c:v", "png", "-"],
            check=True,
            capture_output=True,
            timeout=90,
        ).stdout
        marker = b"\x89PNG\r\n\x1a\n"
        shown = raw.split(marker)[1:]
        for name, picture, frame in (
            ("first", shown[0], self.saved.frames.start),
            ("last", shown[-1], self.saved.frames.end),
        ):
            with Image.open(io.BytesIO(marker + picture)) as image:
                wanted = Image.open(self.run.stored(frame.path)).resize(image.size)
                off = max(ImageStat.Stat(ImageChops.difference(image, wanted)).mean)
            self.run.check(f"the {name} picture is the chosen frame", off < 8, round(off, 2))


def _check_free(run: Run, fake: Any, operation: Any, code: str) -> None:
    run.check(f"the take failed as {code}", operation.failure_code == code, operation.failure_code)
    ledger = run.ledger(operation)
    run.check("nothing is charged", ledger is None or ledger["status"] == "released", ledger)
    run.check("no job was submitted", not fake.submits, len(fake.submits))
    run.record(operation, fake)


def ready(run: Run, *, wide: bool) -> None:
    fake, stage = _fake(), Stage(run, wide=wide)
    operation = stage.finish(fake, stage.submit(fake))
    _check_ready(run, operation)
    run.check("one job was submitted", len(fake.submits) == 1, len(fake.submits))
    run.check("two pictures were uploaded", fake.seen("upload") == 2, fake.seen("upload"))
    price = 0.3 if wide else 0.2
    run.check("the price is the approved one", float(operation.actual_usd) == price, price)
    stage.check_ends(operation)
    run.check("the join uses the take", stage.accept(operation).accepted)
    run.record(operation, fake)


def double_tap(run: Run) -> None:
    fake, stage = _fake(), Stage(run)
    first, second = stage.submit(fake), stage.submit(fake)
    run.check("both taps name one take", first.id == second.id)
    operation = stage.finish(fake, first)
    _check_ready(run, operation)
    run.check("one job was submitted", len(fake.submits) == 1, len(fake.submits))
    run.record(operation, fake)


def upload_fails(run: Run) -> None:
    fake, stage = _fake(upload_answers=["accept", "put_500"]), Stage(run)
    _check_free(run, fake, stage.submit(fake), "upload_failed")


def crash_after_upload(run: Run) -> None:
    class Crash(BaseException):
        pass

    def crash() -> None:
        if fake.seen("upload") == 2:
            raise Crash

    fake, stage = _fake(), Stage(run)
    fake.on_answer["upload"] = crash
    try:
        stage.submit(fake)
    except Crash:
        run.db.rollback()
    fake.on_answer.clear()
    run.reconcile(minutes=10)
    _check_free(run, fake, stage.submit(fake), "submit_abandoned")


def lost_response(run: Run) -> None:
    fake, stage = _fake(submit_behaviour="drop_response"), Stage(run)
    operation = stage.submit(fake)
    fake.submit_behaviour = "accept"
    run.reconcile(minutes=10)
    operation = stage.finish(fake, stage.submit(fake))
    run.check("the take is unknown", operation.state == "unknown", operation.state)
    ledger = run.ledger(operation)
    run.check("the estimate stays counted", ledger["status"] == "unknown", ledger["status"])
    run.check("it was never sent again", len(fake.submits) == 1, len(fake.submits))
    run.record(operation, fake)


def cancelled(run: Run) -> None:
    from app.services import fal_video_jobs as jobs

    fake, stage = _fake(), Stage(run)
    operation = stage.submit(fake)
    jobs.cancel_video_job(run.db, operation.id, **stage.where, client=fake.client())
    operation = stage.finish(fake, operation)
    run.check("the take is cancelled", operation.state == "cancelled", operation.state)
    ledger = run.ledger(operation)
    run.check("the reservation is released", ledger["status"] == "released", ledger["status"])
    run.record(operation, fake)


def budget_out(run: Run) -> None:
    from app.config import settings

    before, settings.ai_fal_video_budget_usd = settings.ai_fal_video_budget_usd, 0.01
    try:
        fake, stage = _fake(), Stage(run)
        _check_free(run, fake, stage.submit(fake), "budget_unavailable")
        run.check("fal was never contacted", not fake.requests, len(fake.requests))
    finally:
        settings.ai_fal_video_budget_usd = before


def bad_frames(run: Run) -> None:
    from dataclasses import replace

    from app.services import fal_video_jobs as jobs
    from app.services.effect_routing import HAPPY_WAN_I2V
    from app.services.frame_inputs import FrameInputs
    from app.services.saved_joins import take_payload

    fake, stage, stranger = _fake(), Stage(run), Stage(Run("stranger", run.out))
    own = stage.saved.frames
    payload = take_payload(stage.saved, seconds=stage.seconds, **ASK)

    def refused(frames: Any, take_payload: dict[str, Any], approved: str) -> str | None:
        try:
            jobs.submit_video_job(
                run.db,
                **stage.where,
                take_key=str(uuid.uuid4()),
                model=HAPPY_WAN_I2V,
                payload=take_payload,
                approved_digest=approved,
                ctx=run.ctx,
                frames=frames,
                client=fake.client(),
            )
        except jobs.VideoJobRefused as exc:
            run.db.rollback()
            return exc.code
        return None

    approved = stage.quote().approved_digest
    foreign = FrameInputs(own.start, replace(own.end, path=stranger.saved.frames.end.path))
    swapped = FrameInputs(own.end, own.start)
    for name, code, frames, asked in (
        ("another creator's frame", "frame_not_owned", foreign, payload),
        ("another picture than approved", "digest_mismatch", swapped, payload),
        ("no frames", "unpriced", None, payload),
        ("1080p", "unpriced", own, {**payload, "resolution": "1080p"}),
        ("4 seconds", "unpriced", own, {**payload, "duration": 4}),
    ):
        got = refused(frames, asked, approved)
        run.check(f"{name}: {code}", got == code, got)
    run.stored(own.end.path).write_bytes(run.stored(own.start.path).read_bytes())
    got = refused(own, payload, approved)
    run.check("a replaced file: frame_changed", got == "frame_changed", got)
    run.stored(own.end.path).unlink()
    got = refused(own, payload, approved)
    run.check("a deleted file: frame_missing", got == "frame_missing", got)
    run.check("fal was never contacted", not fake.requests, len(fake.requests))
    stranger.run.db.close()


def stale_join(run: Run) -> None:
    from app.services import saved_joins
    from app.services.reference_frames import Framing

    fake, stage = _fake(), Stage(run)
    operation, bought_for = stage.submit(fake), stage.saved.version
    stage.store.set_framing("b", Framing(x=0.05, y=0.05, width=0.9, height=0.9))
    stage.save()
    operation = stage.finish(fake, operation)
    late = stage.accept(operation)
    run.check("the late take is refused as stale", late.stale and not late.accepted)
    offered = [option["kind"] for option in late.options]
    run.check("the creator is offered her choices", len(offered) == 3, offered)
    run.check("the join shows no take", stage.saved.take_id is None)
    stage.saved = saved_joins.restore_join(
        run.db,
        **stage.where,
        join_id=stage.join_id,
        version=bought_for,
        expected_version=stage.saved.version,
    )
    run.check("after Undo the take is accepted", stage.accept(operation).accepted)
    run.check("one job was submitted", len(fake.submits) == 1, len(fake.submits))
    run.record(operation, fake)


def reuse(run: Run) -> None:
    from app.services import fal_video_jobs as jobs

    fake, stage = _fake(), Stage(run, wide=True)
    operation = stage.finish(fake, stage.submit(fake))
    other = Stage(run, wide=True)  # the same pictures in another join: a loop, another language
    asked = len(fake.requests)
    found = jobs.find_admitted_take(run.db, **other.where, input_digest=other.quote().input_digest)
    run.check("the finished take is found", found is not None and found.id == operation.id)
    run.check("the other join uses it", other.accept(found, chosen=True).accepted)
    run.check("fal was not contacted again", len(fake.requests) == asked)
    run.check("one job was submitted", len(fake.submits) == 1, len(fake.submits))
    run.record(operation, fake)


SCENARIOS = {
    "ready-portrait": partial(ready, wide=False),
    "ready-landscape": partial(ready, wide=True),
    "double-tap": double_tap,
    "upload-fails": upload_fails,
    "crash-after-upload": crash_after_upload,
    "lost-response": lost_response,
    "cancelled": cancelled,
    "budget-out": budget_out,
    "bad-frames": bad_frames,
    "stale-join": stale_join,
    "reuse": reuse,
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path(".image-video-verify"))
    parser.add_argument("--scenario", action="append", choices=["all", *SCENARIOS])
    args = parser.parse_args()
    args.live_fal = False
    asked = args.scenario or ["all"]
    args.out.mkdir(parents=True, exist_ok=True)
    configure(args)
    lock = hold_database()
    _clear_fake_spend()
    reports = []
    for name in list(SCENARIOS) if "all" in asked else asked:
        run = Run(name, args.out)
        try:
            SCENARIOS[name](run)
        except Exception as exc:  # noqa: BLE001 - a crash is a failed scenario, with evidence
            run.check("the scenario ran to its end", False, f"{type(exc).__name__}: {exc}")
        report = run.save()
        reports.append({key: report[key] for key in ("scenario", "passed", "checks")})
        print(f"{'PASS' if report['passed'] else 'FAIL'} {name}")
        for check in report["checks"]:
            if not check["passed"]:
                print(f"  BAD {check['check']}: {check['saw']}")
    lock.close()
    passed = all(report["passed"] for report in reports)
    summary = {"passed": passed, **_revision(), "scenarios": reports}
    (args.out / "report.json").write_text(json.dumps(summary, indent=2, default=str))
    print(f"{'PASS' if passed else 'FAIL'} report: {args.out / 'report.json'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
