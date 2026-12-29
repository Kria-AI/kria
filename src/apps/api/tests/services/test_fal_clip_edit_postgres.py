"""One approved change of the creator's own footage (rows 40-48 of
docs/pipelines/generated-media-fal.md). Rows 1-24 are the shared job path.
"""

from __future__ import annotations

import json
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import HTTPException

from app import storage
from app.models import PlanItemAsset
from app.services import clip_inputs
from app.services import fal_video_jobs as jobs
from app.services.effect_routing import HAPPY_WAN_EDIT
from app.services.generated_media_consent import (
    FOOTAGE_CONSENT_VERSION,
    GENERATED_MEDIA_CONSENT_VERSION,
)
from app.services.reference_frames import Framing
from tests.fixtures.fake_fal import FakeFal
from tests.services import _fal_video_jobs_harness as fal
from tests.services._fal_video_jobs_harness import (  # noqa: F401
    clip,
    no_real_network,
    own_database,
    world,
)

fal.require_postgres()

SNOW = {
    "prompt": "In Video 1, make it snow. Keep the camera, the people and the street as they are.",
    "duration": 2,
    "resolution": "720p",
    "aspect_ratio": "9:16",
    "audio": False,
}


def footage(tmp_path: Path, seconds: float = 4, *, extra: tuple[str, ...] = ()) -> Path:
    """Her clip: 30 fps, wide, with sound."""
    path = tmp_path / "footage.mp4"
    command = [
        *("ffmpeg", "-y", "-v", "error", "-f", "lavfi"),
        *("-i", f"testsrc2=size=1280x720:rate=30:duration={seconds}"),
        *("-f", "lavfi", "-i", f"sine=duration={seconds}"),
        *("-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", *extra),
        *("-c:a", "aac", str(path)),
    ]
    subprocess.run(command, check=True)
    return path


def cut(stage, tmp_path, **changes):
    asked = {"start_s": 1.0, "seconds": 2, "canvas": "9:16", "crop": None, **changes}
    local = clip_inputs.cut_clip(footage(tmp_path), tmp_path / "piece.mp4", **asked)
    folder = f"users/{stage.user.id}/plan/{stage.item.id}/pool/edit/"
    return clip_inputs.store_clip(folder, local, seconds=asked["seconds"])


@pytest.fixture
def stage(world, monkeypatch):  # noqa: F811
    def metadata(path):
        if path not in world.objects:
            raise FileNotFoundError(path)
        return storage.ObjectMetadata(path, "77", None, len(world.objects[path]), "video/mp4")

    monkeypatch.setattr(storage, "object_metadata", metadata)
    world.fake = FakeFal()
    world.set_consent(FOOTAGE_CONSENT_VERSION)
    return world


def submit(stage, source, payload=SNOW, take="take-1", *, approved=None):
    stage.takes.add(take)
    approved = (
        approved or jobs.quote_video_job(HAPPY_WAN_EDIT, payload, source=source).approved_digest
    )
    return jobs.submit_video_job(
        stage.db,
        owner_id=stage.user.id,
        item_id=stage.item.id,
        take_key=take,
        model=HAPPY_WAN_EDIT,
        payload=payload,
        approved_digest=approved,
        ctx=stage.ctx,
        source=source,
        client=stage.fake.client(),
    )


def assert_untouched(stage):
    assert stage.fake.requests == []
    assert stage.ledger() == []
    assert stage.only_operation() is None


def test_her_shot_goes_out_silent_and_comes_back_changed(stage, tmp_path):
    source = cut(stage, tmp_path, crop=Framing(x=0.5, y=0.0, width=0.31640625, height=1.0))
    op = submit(stage, source)
    stage.drain()
    op = stage.op(op.id)
    assert (op.state, op.failure_code, op.model) == ("ready", None, HAPPY_WAN_EDIT)
    assert op.estimate_usd == op.actual_usd == Decimal("0.40")  # row 40: 2 s in and 2 s out
    assert stage.ledger() == [("settled", 0.40)]

    (sent,) = stage.fake.submits
    link = sent["payload"].pop("video_url")
    assert sent["payload"] == {  # row 46
        "prompt": SNOW["prompt"],
        "resolution": "720p",
        "audio": False,
    }
    (upload,) = [r for r in stage.fake.requests if r.method == "PUT"]
    plain, _, signature = link.partition("?")
    assert plain == str(upload.url.copy_with(query=None)) and signature  # row 49
    assert upload.content == stage.objects[source.path]  # row 43
    (video,) = fal._streams(upload.content)  # row 42: one stream, no sound
    assert (video["width"], video["height"], video["nb_frames"]) == (720, 1280, "48")  # row 41

    assert plain not in json.dumps(op.request_metadata)
    asset = stage.db.get(PlanItemAsset, op.asset_id)
    assert (asset.analysis["width"], asset.analysis["height"]) == (1080, 1920)
    (copy,) = fal._streams(stage.objects[op.output_path])
    assert copy["nb_frames"] == "60"  # row 51: fal answers a little short, the copy never is


@pytest.mark.parametrize(
    "change",
    [
        {"resolution": "1080p"},
        {"duration": 1},
        {"duration": 3},
        {"duration": 6},
        {"audio": True},
        {"aspect_ratio": "adaptive"},
        {"prompt": " "},
        {"video_url": "https://v3.fal.media/files/a.mp4"},
    ],
)
def test_fm40_only_the_priced_edit_is_quoted(stage, tmp_path, change):
    source = cut(stage, tmp_path)
    with pytest.raises(jobs.VideoJobRefused) as refused:
        submit(stage, source, {**SNOW, **change}, approved="0" * 64)
    assert refused.value.code == "unpriced"
    assert_untouched(stage)


def test_fm40_the_clip_and_the_model_go_together(stage, tmp_path):
    source = cut(stage, tmp_path)
    for model, given in ((HAPPY_WAN_EDIT, None), (jobs.HAPPY_WAN_PRIME_T2V, source)):
        with pytest.raises(jobs.VideoJobRefused) as refused:
            jobs.quote_video_job(model, SNOW, source=given)
        assert refused.value.code == "unpriced"


def test_fm41_footage_that_is_too_short_is_refused(tmp_path):
    with pytest.raises(clip_inputs.ClipRefused) as refused:
        clip_inputs.cut_clip(
            footage(tmp_path), tmp_path / "piece.mp4", start_s=3.0, seconds=2, canvas="9:16"
        )
    assert refused.value.code == "clip_too_short"


@pytest.mark.parametrize("what", ["stranger", "gone", "replaced"])
def test_fm44_only_the_approved_piece_of_this_post_is_sent(stage, tmp_path, what):
    source = cut(stage, tmp_path)
    if what == "stranger":
        source = clip_inputs.ClipInput(**{**vars(source), "path": "users/x/plan/y/pool/a.mp4"})
    elif what == "gone":
        stage.objects.pop(source.path)
    else:
        stage.objects[source.path] += b"0"
    with pytest.raises(jobs.VideoJobRefused) as refused:
        submit(stage, source)
    assert (
        refused.value.code
        == {
            "stranger": "clip_not_owned",
            "gone": "clip_missing",
            "replaced": "clip_changed",
        }[what]
    )
    assert_untouched(stage)


def test_fm45_the_notice_about_still_frames_does_not_cover_footage(stage, tmp_path):
    source = cut(stage, tmp_path)
    stage.set_consent(GENERATED_MEDIA_CONSENT_VERSION)
    with pytest.raises(HTTPException) as refused:
        submit(stage, source)
    assert refused.value.detail == {"code": "generated_media_consent_required"}
    assert_untouched(stage)


def test_fm47_hdr_footage_is_sent_as_sdr(tmp_path):
    hdr = footage(
        tmp_path,
        extra=(
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "arib-std-b67",
            "-colorspace",
            "bt2020nc",
        ),
    )
    piece = clip_inputs.cut_clip(hdr, tmp_path / "piece.mp4", start_s=0.0, seconds=2, canvas="9:16")
    (video,) = fal._streams(piece.read_bytes())
    assert (video["color_transfer"], video["color_primaries"]) == ("bt709", "bt709")


def test_fm48_a_failed_upload_costs_nothing(stage, tmp_path):
    source = cut(stage, tmp_path)
    stage.fake.upload_answers = ["http_500"]
    op = submit(stage, source)
    assert (op.state, op.failure_code) == ("failed", "upload_failed")
    assert stage.fake.submits == []
    assert stage.ledger() == [("released", None)]


def test_fm49_an_upload_that_cannot_be_signed_is_never_sent(stage, tmp_path):
    source = cut(stage, tmp_path)
    stage.fake.sign_status = 403
    op = submit(stage, source)
    assert (op.state, op.failure_code) == ("failed", "upload_failed")
    assert stage.fake.submits == []
    assert stage.ledger() == [("released", None)]


@pytest.mark.parametrize("units, ledger", [("0", "released"), ("4", "settled"), (None, "settled")])
def test_fm50_a_refused_clip_is_free_when_fal_bills_no_units(stage, tmp_path, units, ledger):
    source = cut(stage, tmp_path)
    stage.fake.result_status = 422
    stage.fake.result_headers = {"x-fal-billable-units": units} if units else {}
    op = submit(stage, source)
    stage.drain()
    op = stage.op(op.id)
    assert (op.state, op.failure_code) == ("failed", "provider_failed")
    assert [row[0] for row in stage.ledger()] == [ledger]
