"""One approved image-to-video take from two stored frames (KRI-1818).

Rows 25-34 and 38 of docs/pipelines/generated-media-fal.md. Rows 1-24 are the shared job path,
covered by the `test_fal_video_jobs_*` files.
"""

from __future__ import annotations

import io
import json
import subprocess
import uuid
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageStat
from sqlalchemy import func, select, text
from structlog.testing import capture_logs

from app import storage
from app.models import GeneratedMediaOperation, PlanItem, PlanItemAsset
from app.services import fal_transport
from app.services import fal_video_jobs as jobs
from app.services.effect_routing import HAPPY_WAN_I2V
from app.services.frame_inputs import FrameInput, FrameInputs, frame_identity
from tests.fixtures.fake_fal import FakeFal
from tests.services import _fal_video_jobs_harness as fal
from tests.services._fal_video_jobs_harness import (  # noqa: F401
    BOOT,
    MODEL,
    WorkerCrash,
    clip,
    no_real_network,
    own_database,
    world,
)

fal.require_postgres()

TALL = {
    "prompt": "Move through the red smoke into the stadium. One continuous shot.",
    "duration": 2,
    "resolution": "720p",
    "aspect_ratio": "9:16",
    "audio": False,
}
WIDE = {**TALL, "duration": 3, "aspect_ratio": "16:9"}


def picture(color: str, size=(720, 1280)) -> bytes:
    """Uneven on purpose, so that a flipped, cropped or swapped picture does not match."""
    image = Image.new("RGB", size, color)
    width, height = size
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width // 2, height // 4), fill="white")
    draw.rectangle((width // 2, height // 2, width, height), fill="black")
    content = io.BytesIO()
    image.save(content, "PNG")
    return content.getvalue()


def keep(stage, name: str, content: bytes, *, item_id=None, owner_id=None) -> FrameInput:
    folder = f"users/{owner_id or stage.user.id}/plan/{item_id or stage.item.id}/pool/join"
    path = f"{folder}/{name}.png"
    stage.objects[path] = content
    return FrameInput(path=path, generation="77", **frame_identity(content))


def pair(stage, size=(720, 1280)) -> FrameInputs:
    return FrameInputs(
        keep(stage, "start", picture("red", size)), keep(stage, "end", picture("blue", size))
    )


@pytest.fixture
def stage(world, monkeypatch):  # noqa: F811
    """The shared world with a fal that makes clips from what it was sent."""

    def metadata(path):
        if path not in world.objects:
            raise FileNotFoundError(path)
        return storage.ObjectMetadata(path, "77", None, len(world.objects[path]), "image/png")

    monkeypatch.setattr(storage, "object_metadata", metadata)
    world.fake = FakeFal()
    return world


def submit(stage, frames, payload=TALL, take="take-1", *, approved=None, metadata=None):
    stage.takes.add(take)
    approved = approved or jobs.quote_video_job(HAPPY_WAN_I2V, payload, frames).approved_digest
    return jobs.submit_video_job(
        stage.db,
        owner_id=stage.user.id,
        item_id=stage.item.id,
        take_key=take,
        model=HAPPY_WAN_I2V,
        payload=payload,
        approved_digest=approved,
        ctx=stage.ctx,
        frames=frames,
        metadata=metadata,
        client=stage.fake.client(),
    )


def assert_untouched(stage):
    assert stage.fake.requests == []
    assert stage.ledger() == []
    assert stage.only_operation() is None


def shown(video: bytes, tmp_path) -> list[Image.Image]:
    """The first and last picture of a stored clip."""
    path = tmp_path / f"{uuid.uuid4()}.mp4"
    path.write_bytes(video)
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-f", "image2pipe", "-c:v", "png", "-"],
        check=True,
        capture_output=True,
    ).stdout
    marker = b"\x89PNG\r\n\x1a\n"
    parts = raw.split(marker)[1:]
    return [Image.open(io.BytesIO(marker + part)).convert("RGB") for part in (parts[0], parts[-1])]


def difference(image: Image.Image, wanted: bytes) -> float:
    target = Image.open(io.BytesIO(wanted)).resize(image.size)
    return max(ImageStat.Stat(ImageChops.difference(image, target)).mean)


@pytest.mark.parametrize(
    "payload, size, copy, cost",
    [(TALL, (720, 1280), (1080, 1920), "0.20"), (WIDE, (1280, 720), (1920, 1080), "0.30")],
)
def test_two_frames_become_a_clip_that_starts_and_ends_on_them(
    stage, tmp_path, payload, size, copy, cost
):
    frames = pair(stage, size)
    op = submit(stage, frames, payload)
    stage.drain()
    op = stage.op(op.id)
    assert (op.state, op.failure_code, op.model) == ("ready", None, HAPPY_WAN_I2V)
    assert (op.estimate_usd, op.actual_usd) == (Decimal(cost), Decimal(cost))
    assert stage.ledger() == [("settled", float(cost))]

    (sent,) = stage.fake.submits
    links = {key: sent["payload"].pop(key) for key in ("start_image_url", "end_image_url")}
    assert sent == {"model": HAPPY_WAN_I2V, "payload": payload}
    uploads = [r for r in stage.fake.requests if r.method == "PUT"]
    assert [r.content for r in uploads] == [
        stage.objects[frames.start.path],
        stage.objects[frames.end.path],
    ]
    plain = [link.partition("?")[0] for link in links.values()]
    assert plain == [str(r.url.copy_with(query=None)) for r in uploads]
    assert all("Authorization" not in r.headers for r in uploads)

    asset = stage.db.get(PlanItemAsset, op.asset_id)
    assert (asset.analysis["width"], asset.analysis["height"]) == copy
    assert (asset.analysis["display_width"], asset.analysis["display_height"]) == copy
    assert asset.aspect == pytest.approx(copy[0] / copy[1])
    (video,) = fal._streams(stage.objects[op.output_path])
    assert (video["width"], video["height"], video["avg_frame_rate"]) == (*copy, "30/1")
    first, last = shown(stage.objects[op.output_path], tmp_path)
    assert difference(first, stage.objects[frames.start.path]) < 4
    assert difference(last, stage.objects[frames.end.path]) < 4
    assert difference(first, stage.objects[frames.end.path]) > 40


# Row 25


@pytest.mark.parametrize(
    "change",
    [
        {"resolution": "1080p"},
        {"resolution": "480p"},
        {"resolution": None},
        {"duration": 1},
        {"duration": 4},
        {"duration": 2.0},
        {"duration": None},
        {"aspect_ratio": "adaptive"},
        {"aspect_ratio": "1:1"},
        {"aspect_ratio": ["9:16"]},
        {"audio": True},
        {"audio": None},
        {"prompt": " "},
        {"start_image_url": "https://v3.fal.media/files/a.png"},
    ],
)
def test_only_the_priced_two_frame_request_is_quoted(stage, change):
    frames = pair(stage)
    payload = {key: value for key, value in {**TALL, **change}.items() if value is not None}
    with pytest.raises(jobs.VideoJobRefused) as refused:
        submit(stage, frames, payload, approved="0" * 64)
    assert refused.value.code == "unpriced"
    assert_untouched(stage)


def test_frames_go_with_image_to_video_and_nothing_else(stage):
    for model, payload, frames in ((HAPPY_WAN_I2V, TALL, None), (MODEL, BOOT, pair(stage))):
        with pytest.raises(jobs.VideoJobRefused) as refused:
            jobs.quote_video_job(model, payload, frames)
        assert refused.value.code == "unpriced"


def test_a_frame_of_another_shape_is_refused(stage):
    with pytest.raises(jobs.VideoJobRefused) as refused:
        submit(stage, pair(stage, (1280, 720)), TALL, approved="0" * 64)
    assert refused.value.code == "frame_aspect"
    assert_untouched(stage)


def test_an_approved_text_clip_keeps_its_digest():
    """Written down from the code before two-frame clips: offers already shown stay valid."""
    quote = jobs.quote_video_job(MODEL, {**BOOT, "prompt": "a cup"})
    assert quote.approved_digest == (
        "79f26dccd76d68250486dd5d245bb52311942de25eba46bf4e13843a85ef5b5b"
    )


# Rows 26 and 27


def _other_post(stage):
    item = PlanItem(content_plan_id=stage.item.content_plan_id, position=1, idea="another")
    stage.db.add(item)
    stage.db.commit()
    return item


@pytest.mark.parametrize("whose", ["another creator", "another post", "outside", "climbs out"])
def test_a_foreign_frame_is_refused_unread(stage, monkeypatch, whose):
    own = pair(stage)
    content = picture("green")
    if whose == "another creator":
        end = keep(stage, "end", content, owner_id=uuid.uuid4())
    elif whose == "another post":
        end = keep(stage, "end", content, item_id=_other_post(stage).id)
    elif whose == "outside":
        end = replace(own.end, path="generative-jobs/a.png")
    else:
        end = replace(own.end, path=own.end.path.replace("/join/", "/../../../x/"))
    read = []
    known = storage.object_metadata
    monkeypatch.setattr(storage, "object_metadata", lambda path: read.append(path) or known(path))
    with pytest.raises(jobs.VideoJobRefused) as refused:
        submit(stage, FrameInputs(own.start, end))
    assert refused.value.code == "frame_not_owned"
    assert end.path not in read
    assert_untouched(stage)


@pytest.mark.parametrize(
    "stored, code",
    [
        (None, "frame_missing"),
        (picture("green"), "frame_changed"),
        (b"not a picture", "frame_unusable"),
        (picture("blue")[:-200], "frame_unusable"),
    ],
)
def test_a_frame_that_is_not_the_approved_one_is_refused(stage, stored, code):
    frames = pair(stage)
    if stored is None:
        del stage.objects[frames.end.path]
    else:
        stage.objects[frames.end.path] = stored
    with pytest.raises(jobs.VideoJobRefused) as refused:
        submit(stage, frames)
    assert refused.value.code == code
    assert_untouched(stage)


def test_a_replaced_generation_is_refused(stage):
    frames = pair(stage)
    old = FrameInputs(frames.start, replace(frames.end, generation="76"))
    with pytest.raises(jobs.VideoJobRefused) as refused:
        submit(stage, old)
    assert refused.value.code == "frame_changed"
    assert_untouched(stage)


def test_another_picture_is_another_approval(stage):
    frames = pair(stage)
    approved = jobs.quote_video_job(HAPPY_WAN_I2V, TALL, frames).approved_digest
    swapped = FrameInputs(frames.end, frames.start)
    recropped = FrameInputs(frames.start, keep(stage, "end-2", picture("navy")))
    for changed in (swapped, recropped):
        with pytest.raises(jobs.VideoJobRefused) as refused:
            submit(stage, changed, approved=approved)
        assert refused.value.code == "digest_mismatch"
    assert_untouched(stage)
    # The same picture kept somewhere else is the same approval.
    moved = FrameInputs(keep(stage, "copy", picture("red")), frames.end)
    assert jobs.quote_video_job(HAPPY_WAN_I2V, TALL, moved).approved_digest == approved


# Rows 28 to 30


@pytest.mark.parametrize(
    "answers",
    [
        ["http_500"],
        ["http_403"],
        ["put_500"],
        ["lost"],
        ["foreign_url"],
        ["accept", "put_403"],
    ],
)
def test_a_failed_upload_costs_nothing(stage, answers):
    stage.fake.upload_answers = answers
    op = submit(stage, pair(stage))
    assert (op.state, op.failure_code, op.actual_usd) == ("failed", "upload_failed", None)
    assert "ledger_refusal" not in op.request_metadata
    assert stage.ledger() == [("released", None)]
    assert stage.fake.submits == []
    assert submit(stage, pair(stage)).id == op.id
    assert stage.fake.submits == []


@pytest.mark.parametrize("uploaded", [1, 2])
def test_a_crash_after_an_upload_never_reached_the_model(stage, uploaded):
    def crash():
        if stage.fake.seen("upload") == uploaded:
            raise WorkerCrash

    stage.fake.on_answer["upload"] = crash
    with pytest.raises(WorkerCrash):
        submit(stage, pair(stage))
    stage.db.rollback()
    assert stage.only_operation().state == "pending"
    stage.reconcile()
    op = stage.only_operation()
    assert (op.state, op.failure_code) == ("failed", "submit_abandoned")
    assert stage.ledger() == [("released", None)]
    stage.fake.on_answer.clear()
    assert submit(stage, pair(stage)).id == op.id
    assert stage.fake.submits == []


@pytest.mark.parametrize("ended_by", ["reconcile", "a deleted post"])
def test_a_take_ended_during_its_upload_is_not_submitted(stage, ended_by):
    """It also proves that the upload holds no lock: both would wait for one."""

    def end():
        if stage.fake.seen("upload") != 2:
            return
        if ended_by == "reconcile":
            stage.reconcile()
        else:
            stage.delete_row("plan_items", stage.item.id)

    stage.fake.on_answer["upload"] = end
    if ended_by == "reconcile":
        assert submit(stage, pair(stage)).failure_code == "submit_abandoned"
    else:
        with pytest.raises(jobs.VideoJobRefused) as refused:
            submit(stage, pair(stage))
        assert refused.value.code == "operation_removed"
    assert stage.fake.submits == []
    assert stage.ledger() == [("released", None)]


def test_no_transaction_is_open_during_an_upload(stage):
    seen = []

    def look():
        with jobs.sync_session() as db:
            seen.append(
                db.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND state LIKE 'idle in transaction%' AND application_name = :name"
                    ),
                    {"name": "fal-upload-test"},
                )
            )

    stage.db.execute(text("SET application_name = 'fal-upload-test'"))
    stage.db.commit()
    stage.fake.on_answer["upload"] = look
    submit(stage, pair(stage))
    assert seen == [0, 0]


# The shared rows once more, on this endpoint


def test_a_lost_submit_is_unknown_and_never_resent(stage):
    stage.fake.submit_behaviour = "drop_response"
    op = submit(stage, pair(stage))
    assert (op.state, op.failure_code) == ("unknown", "provider_outcome_unknown")
    assert stage.ledger() == [("unknown", None)]
    stage.fake.submit_behaviour = "accept"
    stage.reconcile()
    assert submit(stage, pair(stage)).id == op.id
    assert len(stage.fake.submits) == 1
    assert stage.fake.seen("upload") == 2


def test_a_cancelled_take_is_free_and_a_late_poll_changes_nothing(stage):
    op = submit(stage, pair(stage))
    assert stage.cancel(op).state == "cancelled"
    assert stage.ledger() == [("released", None)]
    assert stage.poll(op) == "skipped"
    assert (
        stage.db.scalar(
            select(func.count())
            .select_from(PlanItemAsset)
            .where(PlanItemAsset.user_id == stage.user.id)
        )
        == 0
    )


def test_a_late_duplicate_success_is_kept_once(stage):
    op = submit(stage, pair(stage))
    stage.drain()
    assert stage.poll(op, attempt=1) == "skipped"
    assert jobs.admit_video_job(op.id) == "skipped"
    assert stage.ledger() == [("settled", 0.2)]
    assert stage.fake.seen("download") == 1


def test_an_exhausted_budget_uploads_nothing(stage, monkeypatch):
    monkeypatch.setattr(jobs.settings, "ai_fal_video_budget_usd", 0.1)
    op = submit(stage, pair(stage))
    assert (op.state, op.failure_code) == ("failed", "budget_unavailable")
    assert stage.fake.requests == []


# Rows 31 and 32


def test_a_second_tap_needs_no_frame(stage):
    frames = pair(stage)
    op = submit(stage, frames)
    for frame in (frames.start, frames.end):
        del stage.objects[frame.path]
    assert submit(stage, frames).id == op.id
    with pytest.raises(jobs.VideoJobRefused) as refused:
        submit(stage, frames, {**TALL, "prompt": "Another idea."})
    assert refused.value.code == "take_conflict"
    assert len(stage.fake.submits) == 1


@pytest.mark.parametrize("answers", [[], ["put_500"], ["foreign_url"]])
def test_no_provider_link_is_kept_or_logged(stage, answers, caplog):
    stage.fake.upload_answers = answers
    frames = pair(stage)
    with capture_logs() as logs, caplog.at_level("DEBUG"):
        op = submit(stage, frames)
        stage.drain()
    op = stage.op(op.id)
    assert op.request_metadata["frames"] == frames.as_json()
    said = json.dumps([op.request_metadata, logs], default=str) + caplog.text
    assert "fal.media" not in said and "sig=fake" not in said and "evil.example" not in said


# Row 33


def test_chat_and_the_clip_list_do_not_offer_a_two_frame_clip(stage):
    from app.services import cutaways
    from app.services.generated_scenes import is_generated_scene

    op = submit(stage, pair(stage))
    stage.drain()
    analysis = stage.db.get(PlanItemAsset, stage.op(op.id).asset_id).analysis
    # What `planner`, `matching_footage`, `scene_change` and the app's Visuals skip a clip by.
    assert is_generated_scene(analysis) and analysis["cutaway"] is True
    assert cutaways.list_cutaways(stage.db, stage.user.id, stage.item.id) == []


# Row 38


def test_a_finished_take_is_found_by_its_inputs(stage):
    frames = pair(stage)
    quote = jobs.quote_video_job(HAPPY_WAN_I2V, TALL, frames)

    def find(owner_id=stage.user.id, item_id=stage.item.id, digest=quote.input_digest):
        found = jobs.find_admitted_take(
            stage.db, owner_id=owner_id, item_id=item_id, input_digest=digest
        )
        return found and found.id

    op = submit(stage, frames)
    assert find() is None  # not finished
    stage.drain()
    asked = len(stage.fake.requests)
    assert find() == op.id
    assert len(stage.fake.requests) == asked and len(stage.ledger()) == 1
    assert find(owner_id=uuid.uuid4()) is None
    assert find(item_id=_other_post(stage).id) is None
    other = jobs.quote_video_job(HAPPY_WAN_I2V, {**TALL, "duration": 3}, frames)
    assert find(digest=other.input_digest) is None
    stage.delete_row("plan_item_assets", stage.op(op.id).asset_id)
    stage.db.expire_all()
    assert find() is None


def test_a_new_price_does_not_hide_a_finished_take(stage, monkeypatch):
    frames = pair(stage)
    before = jobs.quote_video_job(HAPPY_WAN_I2V, TALL, frames)
    monkeypatch.setitem(jobs.CURRENT_PRICE_VERSION, HAPPY_WAN_I2V, "next")
    after = jobs.quote_video_job(HAPPY_WAN_I2V, TALL, frames)
    assert after.approved_digest != before.approved_digest
    assert after.input_digest == before.input_digest


def test_both_uploads_end_long_before_reconcile_gives_up():
    longest = 2 * (jobs._FRAME_UPLOAD_S + fal_transport.ANSWER_DEADLINE_S)
    assert timedelta(seconds=longest) < jobs._SUBMIT_LOST / 2


def test_the_worker_that_admits_a_clip_reads_it_from_the_job_alone(stage, tmp_path):
    """On a dev stack one process submits and another one polls."""
    here, there = FakeFal(kept=tmp_path), FakeFal(kept=tmp_path)
    stage.fake = here
    op = submit(stage, pair(stage))
    stage.fake = there
    stage.drain()
    stage.fake = here  # what the teardown counts
    assert stage.op(op.id).state == "ready"
    assert (
        stage.db.scalar(
            select(GeneratedMediaOperation.state).where(GeneratedMediaOperation.id == op.id)
        )
        == "ready"
    )
