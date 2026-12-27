"""KRI-1923 review follow-up: the mute and level rules with older supported app builds, and on a
narrated guided edit. Through the real Save route on real Postgres.

Each build sends its own protocol header and the payload shape its Save code had (git history of
`NativeEditorDocument.encodeSlot`, `commitMix` and the variant level fill; table in
``docs/reviews/kri-1923-own-song-mute-undo.md``). Failure modes there: 17-21.

 17. A protocol 2 or 3 build's unrelated Save unmutes a saved mute or clears the saved level.
 18. A protocol 4-12 build (state version 1) loses a mute or level on an unrelated Save, or its
     Undo keeps the old mute and level.
 19. A row with only an early build's own keys loses a mute.
 20. A narrated guided edit: Undo does not apply, or an unrelated Save loses mute or level.
 21. The variant the phone reopens does not carry the saved level.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from app import storage
from app.config import settings
from app.database import sync_session
from app.models import Job, PlanItem
from app.routes import generative_jobs as gj
from app.schemas import edit_proposal as ep
from tests.kria import effect_group_chain as phone
from tests.kria import test_guided_own_song_save_postgres as own_song
from tests.routes import test_scene_montage as montage
from tests.services.scene_harness import require_test_database

require_test_database()

world = own_song.world
opened = own_song.opened

CURRENT = (99, 2)
# (protocol, editor_state_version) of each Save shape still admitted.
BUILDS = [(2, None), (3, 1), (4, 1), (12, 1), (13, 2), CURRENT]
# Builds with the clip sound button and the original-audio level (#1467, protocol 4).
SOUND_BUILDS = [(4, 1), (12, 1), (13, 2), CURRENT]
# The keys a protocol 2 build's `encodeSlot` names itself; the rest comes from the server row.
EARLY_KEYS = {
    "slot_id",
    "clip_index",
    "in_s",
    "duration_s",
    "duration_beats",
    "removed",
    "transition_after",
    "transition_duration_s",
    "parent_segment_id",
    "look_adjustments",
}


@pytest.fixture(autouse=True)
def _phone_plays_original_sound(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted({*settings.phone_render_verified_features, "audioMix", "narrationAudio"}),
    )


def build_id(build: tuple[int, int | None]) -> str:
    return f"protocol{build[0]}-v{build[1]}"


def send_as(world: Any, build: tuple[int, int | None], **lanes: Any) -> None:
    """One Save from the app build ``build``: its protocol header and its state version."""
    protocol, version = build
    world.protocol = protocol
    variant = phone.variant(world)
    body = {
        "base_generation": gj.variant_render_baseline(variant),
        "guided_revision_number": own_song.timeline(world)["revision_number"],
        **({"editor_state_version": version} if version is not None else {}),
        **lanes,
    }
    try:
        answer = world.http(
            "POST",
            f"/plan-items/{world.edit.item_id}/variants/{montage.VARIANT}/editor-commit",
            json=body,
            headers={"X-Kria-Client-Protocol": str(protocol)},
        )
    finally:
        world.protocol = CURRENT[0]
    assert answer.status_code == 200, (build, answer.text)


def recipe(world: Any) -> Any:
    from app.services.device_render import device_status

    with sync_session() as db:
        return device_status(db.get(Job, world.edit.job_id), montage.VARIANT).request.recipe


def heard(world: Any) -> list[float]:
    [story] = [t for t in recipe(world).tracks if t.kind == "video"]
    return [float(clip.volume) for clip in story.clips]


def saved_level(world: Any) -> tuple[Any, Any]:
    """The level the guided revision and the variant the phone reopens hold."""
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id)
        variant = next(
            v for v in job.assembly_plan["variants"] if v["variant_id"] == montage.VARIANT
        )
        revision = gj._guided_v2_revision(job, variant) or {}
        return (revision.get("audio") or {}).get("original_level"), variant.get(
            "original_audio_level"
        )


def shown_level(world: Any) -> Any:
    """`original_audio_level` on the variant the phone reads when it reopens the editor."""
    return own_song.status(world).get("original_audio_level")


def text_lane(world: Any) -> list[dict[str, Any]]:
    return phone.sections(world)["text_elements"]


def trimmed(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = copy.deepcopy(rows)
    rows[2]["duration_s"] = round(rows[2]["duration_s"] - 1.0, 6)
    return rows


def slipped(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A trim that keeps the length (a narrated edit keeps its voiceover's length)."""
    rows = copy.deepcopy(rows)
    rows[2]["in_s"] = round(rows[2]["in_s"] + 0.5, 6)
    return rows


def reordered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [rows[1], rows[0], rows[2]]


def early_keys(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A row with only an early build's own keys, and the server's `muted` it echoes."""
    return [
        {key: value for key, value in row.items() if key in EARLY_KEYS or key == "muted"}
        for row in rows
    ]


def mute_and_raise(world: Any) -> None:
    """A current build mutes clip 1 and sets the video's own sound to 0.8."""
    rows = opened(world)
    rows[1]["muted"] = True
    send_as(world, CURRENT, timeline_slots=rows, mix={"original_level": 0.8})


def assert_kept(world: Any, muted_slot: str) -> None:
    rows = opened(world)
    assert [row["slot_id"] for row in rows if row.get("muted")] == [muted_slot]
    assert saved_level(world) == (0.8, 0.8)
    assert shown_level(world) == 0.8


# ── 17, 18, 19: unrelated Saves from every admitted build keep the mute and the level ──────


@pytest.mark.parametrize("build", BUILDS, ids=build_id)
def test_17_18_unrelated_saves_from_every_build_keep_the_mute_and_the_level(world, build):
    mute_and_raise(world)
    muted_slot = opened(world)[1]["slot_id"]
    assert heard(world) == [1.0, 0.0, 1.0]
    assert recipe(world).audio.original_volume == pytest.approx(0.8)
    send_as(world, build, text_elements=text_lane(world))
    assert_kept(world, muted_slot)
    send_as(world, build, timeline_slots=trimmed(opened(world)))
    assert_kept(world, muted_slot)
    send_as(world, build, timeline_slots=reordered(opened(world)))
    assert_kept(world, muted_slot)
    assert heard(world) == [0.0, 1.0, 1.0]
    send_as(world, build, timeline_slots=own_song.split(opened(world)))
    rows = opened(world)
    assert [bool(row.get("muted")) for row in rows] == [True, True, False, False]
    assert saved_level(world) == (0.8, 0.8)
    assert recipe(world).audio.original_volume == pytest.approx(0.8)


@pytest.mark.parametrize("build", [(2, None), (3, 1)], ids=build_id)
def test_19_rows_with_only_an_early_builds_keys_keep_the_mute(world, build):
    mute_and_raise(world)
    muted_slot = opened(world)[1]["slot_id"]
    send_as(world, build, timeline_slots=early_keys(reordered(opened(world))))
    assert_kept(world, muted_slot)
    assert heard(world) == [0.0, 1.0, 1.0]


# ── 18: Undo from the builds that have the clip sound button ─────────────────────────────


@pytest.mark.parametrize("build", SOUND_BUILDS, ids=build_id)
def test_18_undo_from_a_build_with_the_sound_button(world, build):
    before = opened(world)
    raised = copy.deepcopy(before)
    for index, row in enumerate(raised):
        row["muted"] = index != 1
    send_as(world, build, timeline_slots=raised, mix={"original_level": 1.0})
    assert heard(world) == [0.0, 1.0, 0.0]
    assert shown_level(world) == 1.0
    send_as(world, build, timeline_slots=before, mix={})
    assert heard(world) == [1.0, 1.0, 1.0]
    assert recipe(world).audio.original_volume == 0.0
    assert saved_level(world) == (None, None)
    assert shown_level(world) is None


# ── 20: a narrated guided edit ────────────────────────────────────────────────────────────

NARRATION = ep.NarrationTrack(
    gcs_path="users/test/narration.m4a",
    generation="2",
    duration_s=12.0,
    words=[
        ep.NarrationWord(text=f"word{i}", start_s=i * 0.3, end_s=(i + 1) * 0.3) for i in range(20)
    ],
)


@pytest.fixture
def _narrated_plan(monkeypatch):  # noqa: ANN001, ANN202
    """The same Montage built as a narrated guided edit: the approval carries her voiceover and
    the pinned recipe its narration bed (the Save reuses that bed, never re-hashes it)."""
    from app.kria.render_assets import RenderFingerprint
    from app.pipeline import phone_guided_plan
    from app.pipeline.phone_recipe_shared import PhoneNarrationBed

    snapshot, digest = ep.EditProposalSnapshot, ep.canonical_media_digest
    used: dict[str, Any] = {}

    def narrated_snapshot(**fields: Any) -> Any:
        used["narration"] = NARRATION.model_copy(update={"duration_s": fields["duration_s"]})
        return snapshot(**{**fields, "narration": used["narration"]})

    compile_plan = phone_guided_plan.compile_phone_guided_plan

    def compile_with_voice(plan: Any, bindings: Any, *args: Any, **options: Any) -> Any:
        if plan.narration is not None and options.get("narration") is None:
            options["narration"] = PhoneNarrationBed(
                plan_item_id="narration-item",
                generation=plan.narration.generation,
                fingerprint=RenderFingerprint(sha256="b" * 64, byte_count=1_048_576),
                duration_s=plan.narration.duration_s,
            )
        return compile_plan(plan, bindings, *args, **options)

    monkeypatch.setattr(ep, "EditProposalSnapshot", narrated_snapshot)
    monkeypatch.setattr(
        ep, "canonical_media_digest", lambda refs, *_: digest(refs, used["narration"])
    )
    monkeypatch.setattr(phone_guided_plan, "compile_phone_guided_plan", compile_with_voice)
    pin = montage._pin
    monkeypatch.setattr(
        montage,
        "_pin",
        lambda edit, **kw: pin(edit, **{**kw, "song_start": None, "durations": (4.0, 4.0, 4.0)}),
    )


@pytest.fixture
def narrated(_narrated_plan, world, monkeypatch):  # noqa: ANN001, ANN201
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id)
        item = db.get(PlanItem, world.edit.item_id)
        item.voiceover_gcs_path = NARRATION.gcs_path
        item.voiceover_generation = NARRATION.generation
        item.voiceover_duration_s = job.assembly_plan["guided_story_execution_plan"]["narration"][
            "duration_s"
        ]
        item.audio_mode = "voiceover"
        db.commit()
    # The world's setup pins its own feature list; the narration bed needs this one too.
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted({*settings.phone_render_verified_features, "narrationAudio"}),
    )
    read = storage.object_metadata

    def metadata(path: str) -> Any:
        if path == NARRATION.gcs_path:
            return storage.ObjectMetadata(path, NARRATION.generation, None, 1000, "audio/mp4")
        return read(path)

    monkeypatch.setattr(storage, "object_metadata", metadata)
    return world


def test_20_the_narrated_guided_edit_is_narrated_and_stays_guided(narrated):
    with sync_session() as db:
        job = db.get(Job, narrated.edit.job_id)
        assert job.assembly_plan["guided_story_execution_plan"]["narration"]
    send_as(narrated, CURRENT, timeline_slots=opened(narrated))
    assert phone.variant(narrated).get("editor_timeline_mode") != "authored"
    assert [t for t in recipe(narrated).tracks if t.kind == "audio"], "her voice still plays"


@pytest.mark.parametrize("build", SOUND_BUILDS, ids=build_id)
def test_20_narrated_undo_of_a_mute_and_of_a_raise(narrated, build):
    before = opened(narrated)
    rows = copy.deepcopy(before)
    rows[1]["muted"] = True
    send_as(narrated, build, timeline_slots=rows)
    assert heard(narrated) == [1.0, 0.0, 1.0]
    send_as(narrated, build, timeline_slots=before)
    assert heard(narrated) == [1.0, 1.0, 1.0]
    raised = copy.deepcopy(before)
    for index, row in enumerate(raised):
        row["muted"] = index != 1
    send_as(narrated, build, timeline_slots=raised, mix={"original_level": 1.0})
    assert heard(narrated) == [0.0, 1.0, 0.0]
    assert saved_level(narrated) == (1.0, 1.0)
    send_as(narrated, build, timeline_slots=before, mix={})
    assert heard(narrated) == [1.0, 1.0, 1.0]
    assert saved_level(narrated) == (None, None)


@pytest.mark.parametrize("build", BUILDS, ids=build_id)
def test_20_narrated_unrelated_saves_keep_the_mute_and_the_level(narrated, build):
    mute_and_raise(narrated)
    muted_slot = opened(narrated)[1]["slot_id"]
    send_as(narrated, build, text_elements=text_lane(narrated))
    assert_kept(narrated, muted_slot)
    send_as(narrated, build, timeline_slots=slipped(opened(narrated)))
    assert_kept(narrated, muted_slot)
    send_as(narrated, build, timeline_slots=reordered(opened(narrated)))
    assert_kept(narrated, muted_slot)
    assert heard(narrated) == [0.0, 1.0, 1.0]


# ── 21: the reopened editor reads the level it must send back ────────────────────────────


def test_21_the_variant_the_phone_reopens_carries_the_saved_level(world):
    assert shown_level(world) is None
    send_as(world, CURRENT, mix={"original_level": 0.8})
    assert shown_level(world) == 0.8
    assert own_song.status(world)["editor_capabilities"]["original_audio"]["editable"] is True
