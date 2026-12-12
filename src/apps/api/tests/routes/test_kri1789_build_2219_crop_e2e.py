"""KRI-1789: build 2219 (TestFlight) crops one main clip against this backend, end to end.

Tadic's rollout gate (#prs, 2026-12-12): before the Crop capability reaches creators on the next
Fly deploy, prove Crop -> Save -> reopen -> export with the signed older build 2219 on a supported
authored timeline. Build 2219 is TestFlight run 48200966758 (commit c8fbc7700). It sends the same
`X-Kria-Client-Protocol` and `X-Kria-Client-Features` as this branch's app, already shows Crop
wherever the server lists `clips.source_crop` (`NativeEditorComponents.swift`), and writes the crop
onto the slot row as `source_crop` (`NativeEditorRetiming.swift`). Its media engine's crop code is
unchanged on this branch.

This file drives the four calls build 2219 makes, with its headers, through the real app and a
real PostgreSQL: the status read the editor opens from (`editorVariant`), the editor-commit Save,
the status read on reopen, and the device-render read its export compiles from. The recipe that
read returns is the cross-platform fixture `main-clip-crop-build-2219-recipe.json`, which
`MainClipCropParityTests.testBuild2219ServerRecipeCropsOnlyThatClipInPreviewAndExport` renders
through the engine (run against build 2219's own engine sources too). Only auth is overridden.

Ways this round trip can fail, each asserted below (F1-F12 are in
`test_kri1789_main_clip_crop.py`):

F13. The status read build 2219 makes hides or greys Crop on an authored Talk to Camera or
     Montage edit (for example a protocol gate above build 2219's).
F14. Build 2219's Save (the rows it read, with `source_crop` on one row) is refused: 409, 422 or
     a 426 `client_update_required`.
F15. The Save keeps the crop, but the recipe build 2219 renders from drops it, or puts it on the
     next clip or on a later placement of the same source.
F16. The crop changes a clip's source window, place, speed or sound in that recipe.
F17. The reopen read drops the crop, so build 2219's next Save would clear it.
F18. The device-render read answers build 2219 with a 426, or requires a capability the device
     has not verified, so its export is refused.
F19. The engine fixture drifts from what the server sends build 2219, so the engine test proves
     a recipe build 2219 never receives. (The title's shaped glyph positions are left out of that
     comparison: HarfBuzz places them in whole pixels on CI's Linux and in fractions on macOS, and
     the engine test checks pixels away from the title.)
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app import storage
from app.auth import get_current_user, get_current_user_or_synthetic
from app.config import settings
from app.database import sync_engine, sync_session
from app.main import app
from app.models import ContentPlan, Job, Persona, PlanItem, User
from app.services.phone_editor_sources import EDITOR_SOURCES_FIELD
from app.services.phone_sources import PHONE_SOURCES_FIELD
from tests.routes._editor_capability_job import capability_job, slot

_database_name = make_url(settings.database_url).database or ""
if not _database_name.endswith("_test"):
    pytest.skip(f"refusing to write fixtures to {_database_name!r}", allow_module_level=True)
try:
    with sync_engine.connect() as _probe:
        _probe.execute(text("SELECT 1"))
except (OperationalError, OSError) as exc:
    pytest.skip(f"test PostgreSQL unavailable: {exc!r}", allow_module_level=True)

# `KriaClientProtocolContract` in `src/apps/ios/Kria/Core/Services.swift` at c8fbc7700.
BUILD_2219 = {
    "X-Kria-Client-Protocol": "74",  # build 2219's own number, not the app's: protocol-literal-ok
    "X-Kria-Client-Features": ",".join(
        [
            "speakerSections",
            "montageLayouts",
            "sceneSets",
            "sceneSegments",
            "sceneAlpha",
            "visualLibraryEditing",
            "visualSourceCrop",
            "captionPieces",
        ]
    ),
}
VARIANT = "original_text"
# The editor's crop rectangle, as `NativeEditorRetiming.setFootageCrop` writes it on the row.
CROP = {"x": 0.3, "y": 0.05, "width": 0.5, "height": 0.9}
FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "ios/Packages/KriaMediaEngine/Tests/KriaMediaEngineTests/Fixtures"
    / "main-clip-crop-build-2219-recipe.json"
)


class Seeded:
    """The authored phone edit as a database row, owned by a fresh creator through a plan item."""

    def __init__(self, monkeypatch, archetype: str):
        job = capability_job(monkeypatch)
        variant = job.assembly_plan["variants"][0]
        variant["resolved_archetype"] = archetype
        assert variant["editor_timeline_mode"] == "authored"
        self.job_id = job.id
        # The one storage boundary: every source the edit uses still has the generation it was
        # bound at (`editor_sources`' liveness check). No object store exists in the test.
        receipts = [
            *(job.assembly_plan.get(PHONE_SOURCES_FIELD) or []),
            *(row.get("source_binding") for row in variant[EDITOR_SOURCES_FIELD]["sources"]),
        ]
        generations = {r["proxy_path"]: r["generation"] for r in receipts if isinstance(r, dict)}
        monkeypatch.setattr(
            storage,
            "object_metadata",
            lambda path: SimpleNamespace(generation=generations[path], size=1),
        )
        self.owner, self.plan_id, self.persona_id, self.item_id = (uuid.uuid4() for _ in range(4))
        with sync_session() as db:
            db.add(User(id=self.owner, email=f"{self.owner}@kri1789.test"))
            db.flush()
            db.add(
                Persona(id=self.persona_id, user_id=self.owner, persona_status="ready", persona={})
            )
            db.flush()
            db.add(ContentPlan(id=self.plan_id, user_id=self.owner, persona_id=self.persona_id))
            db.flush()
            db.add(
                PlanItem(
                    id=self.item_id,
                    content_plan_id=self.plan_id,
                    position=1,
                    idea="crop one clip",
                    item_status="ready",
                )
            )
            db.flush()
            db.add(
                Job(
                    id=job.id,
                    user_id=self.owner,
                    mode="content_plan",
                    status=job.status,
                    raw_storage_path="test-only",
                    content_plan_item_id=self.item_id,
                    content_plan_ownership_epoch=0,
                    assembly_plan=copy.deepcopy(job.assembly_plan),
                    all_candidates=copy.deepcopy(job.all_candidates),
                )
            )
            db.flush()
            db.get(PlanItem, self.item_id).current_job_id = job.id
            db.commit()

    def cleanup(self) -> None:
        with sync_session() as db:
            db.execute(
                text("UPDATE plan_items SET current_job_id = NULL WHERE id = :i"),
                {"i": self.item_id},
            )
            db.execute(delete(Job).where(Job.id == self.job_id))
            db.execute(delete(PlanItem).where(PlanItem.id == self.item_id))
            db.execute(delete(ContentPlan).where(ContentPlan.id == self.plan_id))
            db.execute(delete(Persona).where(Persona.id == self.persona_id))
            db.execute(delete(User).where(User.id == self.owner))
            db.commit()


@pytest.fixture
def make(monkeypatch):
    made: list[Seeded] = []
    stack = contextlib.ExitStack()

    def build(archetype: str) -> tuple[Seeded, TestClient]:
        seeded = Seeded(monkeypatch, archetype)
        made.append(seeded)
        owner = SimpleNamespace(id=seeded.owner, email="x@kri1789.test")
        app.dependency_overrides[get_current_user] = lambda: owner
        app.dependency_overrides[get_current_user_or_synthetic] = lambda: owner
        # one client (one event loop) for every request: pooled connections belong to their loop
        client = stack.enter_context(TestClient(app, raise_server_exceptions=True))
        return seeded, client

    yield build
    stack.close()
    app.dependency_overrides.clear()
    for seeded in made:
        seeded.cleanup()


def _opened(client: TestClient, seeded: Seeded) -> dict:
    """The variant build 2219's editor opens from (`editorVariant`: the status read)."""
    response = client.get(f"/generative-jobs/{seeded.job_id}/status", headers=BUILD_2219)
    assert response.status_code == 200, response.text
    return next(v for v in response.json()["variants"] if v["variant_id"] == VARIANT)


def _first_save(client: TestClient, seeded: Seeded) -> dict:
    """An ordinary Save of three clips (clip 0, a different source, clip 0 again later), so the
    edit holds a timeline with a second placement of the cropped source."""
    ids = [str(uuid.uuid5(uuid.NAMESPACE_URL, f"kri-1789-2219/{index}")) for index in range(3)]
    rows = [
        slot(0, in_s=0.0, duration_s=3.0),
        slot(2, in_s=1.0, duration_s=3.0),
        slot(0, in_s=5.0, duration_s=3.0),
    ]
    for row, slot_id in zip(rows, ids, strict=True):
        row["slot_id"] = slot_id
    return _save(client, seeded, _opened(client, seeded), rows)


def _save(client: TestClient, seeded: Seeded, opened: dict, rows: list[dict]) -> dict:
    response = client.post(
        f"/plan-items/{seeded.item_id}/variants/{VARIANT}/editor-commit",
        json={
            "base_generation": opened.get("render_generation_id") or "",
            "editor_state_version": 2,
            "timeline_slots": rows,
        },
        headers=BUILD_2219,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _slots(variant: dict) -> list[dict]:
    return copy.deepcopy((variant.get("user_timeline") or {})["slots"])


def _device_recipe(client: TestClient, seeded: Seeded) -> dict:
    """The recipe build 2219's export compiles from (`DeviceRendering.swift`)."""
    response = client.get(
        f"/me/jobs/{seeded.job_id}/device-render",
        params={"variant_id": VARIANT},
        headers=BUILD_2219,
    )
    assert response.status_code == 200, response.text
    return response.json()["request"]["recipe"]


def _main_clips(recipe: dict) -> dict[str, dict]:
    return {clip["id"]: clip for track in recipe["tracks"] for clip in track["clips"]}


def _shape(clip: dict) -> tuple:
    keys = (
        "source_asset_id",
        "source_start",
        "source_duration",
        "timeline_start",
        "rate",
        "volume",
    )
    return tuple(clip.get(key) for key in keys)


@pytest.mark.parametrize("archetype", ["subtitled", "montage"], ids=["talk-to-camera", "montage"])
def test_build_2219_crops_saves_reopens_and_exports_one_main_clip(make, archetype):
    seeded, client = make(archetype)
    _first_save(client, seeded)
    before = _main_clips(_device_recipe(client, seeded))

    # F13: Crop is open on the edit build 2219 opens.
    opened = _opened(client, seeded)
    clips = opened["editor_capabilities"]["clips"]
    assert clips["source_crop"] == {"editable": True, "reason": None}

    # F14: build 2219's Save, the rows it read with the crop on the first one.
    rows = _slots(opened)
    first, neighbour, again = (row["slot_id"] for row in rows)
    rows[0]["source_crop"] = dict(CROP)
    _save(client, seeded, opened, rows)

    # F17: reopen keeps the crop on that row only.
    reopened = {row["slot_id"]: row for row in _slots(_opened(client, seeded))}
    assert reopened[first]["source_crop"] == CROP
    assert reopened[neighbour].get("source_crop") is None
    assert reopened[again].get("source_crop") is None

    # F15, F16, F18: the recipe build 2219 exports from.
    recipe = _device_recipe(client, seeded)
    after = _main_clips(recipe)
    assert after[first]["source_crop"] == CROP
    assert "source_crop" not in after[neighbour]
    assert "source_crop" not in after[again]
    assert {i: _shape(c) for i, c in after.items()} == {i: _shape(c) for i, c in before.items()}
    assert "sourceCrop" in recipe["required_capabilities"]
    assert set(recipe["required_capabilities"]) <= set(settings.phone_render_verified_features)

    # F19: the engine renders exactly this recipe.
    if archetype == "subtitled":
        _assert_engine_fixture(recipe)


def _stable(recipe: dict) -> dict:
    """The recipe in a fixed key and capability order (`required_capabilities` is a set)."""
    return {**recipe, "required_capabilities": sorted(recipe["required_capabilities"])}


def _comparable(recipe: dict) -> dict:
    """Everything but the title's shaped glyph geometry, which differs by platform (F19)."""
    result = copy.deepcopy(_stable(recipe))
    for layer in result["text_layers"]:
        for run in layer["runs"]:
            run.pop("x", None)
            run.pop("baseline_y", None)
            run["glyphs"] = [glyph["glyph_id"] for glyph in run["glyphs"]]
    return result


def _assert_engine_fixture(recipe: dict) -> None:
    if os.environ.get("KRI1789_WRITE_ENGINE_FIXTURE") == "1":
        FIXTURE.write_text(json.dumps(_stable(recipe), indent=2, sort_keys=True) + "\n")
    assert _comparable(json.loads(FIXTURE.read_text())) == _comparable(recipe), (
        "The engine fixture is not what the server sends build 2219; rerun this test with "
        "KRI1789_WRITE_ENGINE_FIXTURE=1 and rerun the engine test on the new fixture."
    )
