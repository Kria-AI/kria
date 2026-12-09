"""KRI-1789: Crop on one main clip of a phone-rendered open (authored) timeline.

Emir could not crop the main footage of an edit. The phone renders and Saves a creator crop
on any authored timeline once ``sourceCrop`` is verified, and ``_ensure_source_crop_capability``
opens ``clips.source_crop`` there. The device clamp then closed it again unless the edit was a
guided story or a Voiceover edit, so authored Talk to Camera and Montage edits showed a
greyed-out Crop.

Ways this can fail, each asserted below:

1. The capability the app reads keeps Crop closed on an authored Talk to Camera, Montage,
   guided or Voiceover edit.
2. Crop is advertised while the device has not verified ``sourceCrop`` (export would refuse).
3. The advertised Save refuses the crop, so the creator holds work they cannot keep.
4. The Save keeps the crop but the pinned recipe drops it (preview cropped, export not).
5. The crop lands on the neighbour, or on another placement of the same source.
6. The crop changes a clip's length, place on the timeline, speed or sound.
7. Reopen drops the crop, so the next Save silently clears it.
8. Reset leaves the crop in the recipe.

Driven through the route's own Save (``prepare_editor_commit``) and timeline read, on the
authored phone fixture the KRI-1423 Save matrix uses.
"""

from __future__ import annotations

import copy
import uuid

import pytest

from app.config import settings
from app.routes import generative_jobs as gj
from app.services.client_protocol import clear_request_context
from app.services.device_render import device_status
from tests.routes._editor_capability_job import capability_job, slot

VARIANT = "original_text"
CROP = {"x": 0.3, "y": 0.05, "width": 0.5, "height": 0.9}
# The editor's Talk to Camera, Montage (and an authored guided story) and Voiceover formats.
ARCHETYPES = ["subtitled", "montage", "guided_story", "narrated"]


@pytest.fixture(autouse=True)
def _no_client_protocol():
    clear_request_context()
    yield
    clear_request_context()


def _job(monkeypatch, archetype: str):
    job = capability_job(monkeypatch)
    job.assembly_plan["variants"][0]["resolved_archetype"] = archetype
    return job


def _variant(job) -> dict:
    return job.assembly_plan["variants"][0]


def _rows(crop: dict | None) -> list[dict]:
    """Clip 0, a different source, then clip 0 again later in its source: one crop on the first."""
    ids = [str(uuid.uuid5(uuid.NAMESPACE_URL, f"kri-1789/{index}")) for index in range(3)]
    first = slot(0, in_s=0.0, duration_s=3.0)
    if crop is not None:
        first["source_crop"] = crop
    rows = [first, slot(2, in_s=1.0, duration_s=3.0), slot(0, in_s=5.0, duration_s=3.0)]
    for row, slot_id in zip(rows, ids, strict=True):
        row["slot_id"] = slot_id
    return rows


def _save(job, rows: list[dict]) -> None:
    body = gj.EditorCommitRequest.model_validate(
        {
            "base_generation": gj.variant_render_baseline(_variant(job)),
            "editor_state_version": 2,
            "timeline_slots": copy.deepcopy(rows),
        }
    )
    gj.prepare_editor_commit(job, VARIANT, body)


def _clips(job) -> dict[str, object]:
    recipe = device_status(job, VARIANT).request.recipe
    return {clip.id: clip for track in recipe.tracks for clip in track.clips}


def _shape(clip) -> tuple:
    """Everything a crop must leave alone: source window, place, speed and sound."""
    return (
        clip.source_asset_id,
        clip.source_start,
        clip.source_duration,
        clip.timeline_start,
        clip.rate,
        clip.volume,
    )


@pytest.mark.parametrize("archetype", ARCHETYPES)
def test_authored_phone_edit_offers_crop_on_a_main_clip(monkeypatch, archetype):
    job = _job(monkeypatch, archetype)
    capability = gj._editor_capabilities(job, _variant(job))["clips"]["source_crop"]
    assert capability == {"editable": True, "reason": None}


@pytest.mark.parametrize("archetype", ARCHETYPES)
def test_crop_stays_closed_until_the_device_verifies_it(monkeypatch, archetype):
    job = _job(monkeypatch, archetype)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [f for f in settings.phone_render_verified_features if f != "sourceCrop"],
    )
    clips = gj._editor_capabilities(job, _variant(job)).get("clips") or {}
    assert (clips.get("source_crop") or {}).get("editable") is not True


# An authored guided story resolves its sources from the approved guided revision, which this
# fixture does not carry; its crop was open before KRI-1789 and its Save is the guided suite's.
@pytest.mark.parametrize("archetype", [a for a in ARCHETYPES if a != "guided_story"])
def test_main_clip_crop_saves_reopens_and_resets_on_that_clip_only(monkeypatch, archetype):
    job = _job(monkeypatch, archetype)
    first, neighbour, same_source = (row["slot_id"] for row in _rows(None))

    _save(job, _rows(None))
    before = _clips(job)
    assert all(before[i].source_crop is None for i in (first, neighbour, same_source))

    _save(job, _rows(CROP))
    after = _clips(job)
    assert after[first].source_crop.model_dump() == CROP
    assert after[neighbour].source_crop is None
    assert after[same_source].source_crop is None
    assert {i: _shape(c) for i, c in after.items()} == {i: _shape(c) for i, c in before.items()}

    reopened = gj.dispatch_get_timeline(job, VARIANT, sign_url=lambda *_: "https://example.test/m")
    rows = {row["slot_id"]: row for row in reopened["slots"]}
    assert rows[first]["source_crop"] == CROP
    assert rows[neighbour].get("source_crop") is None
    assert rows[same_source].get("source_crop") is None
    _save(job, list(rows.values()))
    assert _clips(job)[first].source_crop.model_dump() == CROP

    _save(job, _rows(None))
    reset = _clips(job)
    assert all(reset[i].source_crop is None for i in (first, neighbour, same_source))
    assert {i: _shape(c) for i, c in reset.items()} == {i: _shape(c) for i, c in before.items()}
