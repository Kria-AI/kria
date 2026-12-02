"""KRI-1733 end to end: chat can add sound effects on a phone edit nobody has Saved yet.

Production job c5647733: a fresh Talking edit, asked "Add sound effects for the title", was
refused with "Sound effects aren't available on this edit". The editor shows the SFX lane for
the same edit, because the HTTP read path derives ``sound_effects`` from the pinned recipe. The
chat base did not, so the family was withheld (an add from an empty base would drop the effects
already playing).

Each link is the real code on real PostgreSQL: the thread and job rows, the planner's editor
target (``planner._load_editor_target`` resolving the chat base and building the snapshot the
model is shown), the copilot's own op parser, the draft compiler, and the phone Save that
recompiles the pinned recipe. The seams: the clip-context read is stubbed to the catalog the
model would be offered, the new effect's catalog path is filled in by hand (the commit route
resolves it from the sound-effect table), and the audio inspection is a fixed asset (no bucket).

Guards for the failure list:
1  the family is offered, with the recipe's own effect indexed as placement 0;
2  the parser takes ``add_sfx`` and the draft keeps the effect already playing plus the new one;
3  the real Save compiles both effects into the phone recipe;
4  the Voiceover lane takes the same path;
5  the kill switch (``sound_effects_enabled`` off) still offers nothing.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.agents.edit_copilot import EditorOperationParseState, parse_editor_operation
from app.config import settings
from app.database import AsyncSessionLocal, sync_engine, sync_session
from app.kria import planner
from app.models import CreationThread, Job, PlanItem
from app.pipeline.phone_narrated_plan import compile_phone_narrated_plan
from app.pipeline.phone_subtitled_lanes import PhoneSubtitledLanes
from app.routes import generative_jobs as gj
from app.services import phone_subtitled_editor as pse
from app.services.client_protocol import clear_request_context
from app.services.device_render import DEVICE_RENDER_FIELD, device_status, pin_device_request
from app.services.kria_editor_ops import compile_editor_ops
from tests.pipeline.test_phone_subtitled_plan import _resolved_sfx, _sfx_asset
from tests.routes import test_phone_subtitled_editor_commit as talking_commit
from tests.routes import test_phone_voiceover_editor_lanes as voiceover_lanes
from tests.tasks import kria_pinned_suggestion_harness as h

_database_name = make_url(settings.database_url).database or ""
if not _database_name.endswith("_test"):
    pytest.skip(f"refusing to write fixtures to {_database_name!r}", allow_module_level=True)
try:
    with sync_engine.connect() as _probe:
        _probe.execute(text("SELECT 1"))
except (OperationalError, OSError) as exc:
    pytest.skip(f"test PostgreSQL unavailable: {exc!r}", allow_module_level=True)

CATALOG = [{"id": "whoosh", "name": "Whoosh", "category": "swoosh", "duration_s": 1.0}]
WHOOSH_PATH = "sound-effects/whoosh/whoosh.m4a"
PLAYING = "sfx-1"


@pytest.fixture(autouse=True)
def _protocol():
    clear_request_context()
    yield
    clear_request_context()


def _seed(monkeypatch, job, variant_id: str) -> h.Seeded:  # noqa: ANN001
    """Move a pinned in-memory phone job onto a real thread whose edit is rendered and ready."""
    plan = json.loads(json.dumps(job.assembly_plan))
    variant = plan["variants"][0]
    variant.update(video_path="generative-jobs/never-saved/output.mp4", render_status="ready")
    seeded = h.seed_ready_thread(variant)
    plan = json.loads(json.dumps(plan).replace(str(job.id), str(seeded.job_id)))
    with sync_session() as db:
        row = db.get(Job, seeded.job_id)
        row.assembly_plan = plan
        row.all_candidates = getattr(job, "all_candidates", None) or row.all_candidates
        db.commit()
    monkeypatch.setattr(
        planner, "_copilot_clip_context", AsyncMock(return_value={"sfx_catalog": CATALOG})
    )
    return seeded


def _talking(monkeypatch) -> h.Seeded:  # noqa: ANN001
    job = talking_commit.phone_job(monkeypatch)
    return _seed(monkeypatch, job, "subtitled")


def _voiceover(monkeypatch) -> h.Seeded:  # noqa: ANN001
    voiceover_lanes._enable(monkeypatch)
    job, variant_id = voiceover_lanes.voiceover_job()
    lanes = PhoneSubtitledLanes(sound_effects=[_resolved_sfx()])
    recipe = compile_phone_narrated_plan(
        [
            voiceover_lanes._step("s0", "c0", start_s=0.0, end_s=4.0, source_start_s=1.5),
            voiceover_lanes._step("s1", "c1", start_s=4.0, end_s=8.0),
            voiceover_lanes._step("s2", "c2", start_s=8.0, end_s=12.0),
        ],
        voiceover_lanes._bindings(),
        voiceover_lanes._narration(duration_s=12.0),
        voiceover_duration_s=12.0,
        mix=0.7,
        caption_cues=voiceover_lanes._CUES,
        lanes=lanes,
    )
    from app.kria.device_render import make_device_request  # noqa: PLC0415

    job.assembly_plan.pop(DEVICE_RENDER_FIELD)
    pin_device_request(
        job,
        make_device_request(job_id=job.id, variant_id=variant_id, revision=1, recipe=recipe),
        base_generation="first",
    )
    return _seed(monkeypatch, job, variant_id)


def _target(seeded: h.Seeded):  # noqa: ANN202
    async def load():  # noqa: ANN202
        async with AsyncSessionLocal() as db:
            item = await db.get(PlanItem, seeded.item_id)
            thread = await db.get(CreationThread, seeded.thread_id)
            assert thread.active_plan_item_id == item.id
            return await planner._load_editor_target(db, thread_id=seeded.thread_id, item=item)

    return asyncio.run(load())


def _load_job(seeded: h.Seeded) -> Job:
    with sync_session() as db:
        job = db.get(Job, seeded.job_id)
        db.expunge(job)
    return job


def _variant_id(job: Job) -> str:
    return job.assembly_plan["variants"][0]["variant_id"]


def _sfx_clips(job: Job, variant_id: str) -> list[str]:
    recipe = device_status(job, variant_id).request.recipe
    return [clip.id for track in recipe.tracks if track.id == "sfx" for clip in track.clips]


def _add_sfx(snapshot: dict) -> dict | None:
    op = {"op": "add_sfx", "effect_id": "whoosh", "at_s": 0.5, "gain": 1.0}
    return parse_editor_operation(op, dict(snapshot), EditorOperationParseState(1.0))


def _chat_adds_a_sound_effect(seeded: h.Seeded, monkeypatch) -> None:  # noqa: ANN001
    job = _load_job(seeded)
    variant_id = _variant_id(job)
    target = _target(seeded)

    assert target is not None, "the editor target must load for a ready, never-saved edit"
    snapshot = target.snapshot
    assert "sfx" in snapshot["allowed_op_families"], snapshot["allowed_op_families"]
    assert [row["id"] for row in snapshot["sfx"]["placements"]] == [PLAYING], (
        "the effect already playing is placement 0"
    )

    parsed = _add_sfx(snapshot)
    assert parsed is not None, "the copilot parser must take add_sfx once the family is offered"

    compiled = compile_editor_ops(job, target.variant, [parsed])
    rows = compiled.payload.sound_effects
    assert [row["id"] for row in rows][0] == PLAYING and len(rows) == 2, (
        "the draft keeps the effect already playing and adds the new one"
    )

    new = rows[1]
    new.update(src_gcs_path=WHOOSH_PATH, duration_s=1.0)
    monkeypatch.setattr(
        pse,
        "inspect_library_asset",
        lambda path, *, asset_id, catalog, catalog_id: _sfx_asset(catalog_id, generation="42"),
    )
    before = _sfx_clips(job, variant_id)
    assert before == [f"sfx-{PLAYING}"]
    gj.prepare_editor_commit(
        job,
        variant_id,
        gj.EditorCommitRequest(base_generation="first", sound_effects=rows),
        user_id=str(seeded.user_id),
        plan_item_id=str(seeded.item_id),
        phone_sfx_catalog_paths={"whoosh": WHOOSH_PATH, "pop": "sound-effects/pop/pop.m4a"},
    )
    after = _sfx_clips(job, variant_id)
    assert len(after) == 2 and before[0] in after, f"the recompiled recipe plays both: {after}"


def test_chat_adds_a_sound_effect_to_a_never_saved_talking_edit(monkeypatch):  # noqa: ANN001
    _chat_adds_a_sound_effect(_talking(monkeypatch), monkeypatch)


def test_chat_adds_a_sound_effect_to_a_never_saved_voiceover_edit(monkeypatch):  # noqa: ANN001
    _chat_adds_a_sound_effect(_voiceover(monkeypatch), monkeypatch)


@pytest.mark.parametrize("build", [_talking, _voiceover])
def test_kill_switch_still_offers_nothing(monkeypatch, build):  # noqa: ANN001
    seeded = build(monkeypatch)
    monkeypatch.setattr(settings, "sound_effects_enabled", False)
    target = _target(seeded)
    families = target.snapshot["allowed_op_families"] if target else []
    assert "sfx" not in families
