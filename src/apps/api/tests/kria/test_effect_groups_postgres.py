"""A generated moment survives save, reopen, undo, old builds and an expired link (KRI-1817),
on real Postgres through the phone's own requests.

The numbers are the ones of "What can go wrong" in docs/pipelines/video-groups.md, written before
the code.
"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.config import settings
from app.database import sync_session
from app.models import CreatorEditDraft, GeneratedMediaOperation, Job, PlanItemAsset
from app.schemas.effect_group import EffectGroup
from app.services import effect_group_takes as takes
from app.services import effect_groups, fal_transport
from app.services.phone_sources import PHONE_SOURCES_FIELD
from app.services.scene_placement import PlacementRefused
from tests.fixtures.fake_fal import fake_clip
from tests.kria import cutaway_chain
from tests.kria import effect_group_chain as phone
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)  # two takes are ordered, made and placed for each project

# Recorded on the code before groups existed: the draft as opened and stored back, the saved video
# after a Save by each kind of build, and the draft opened again after a v2 Save.
BEFORE_GROUPS = {
    "draft": "26953dd5d06bc4b1b73c707148649e595432a1ded340cb8d479e4f517efa690d",
    "saved_v1": "6a701db25c6c60318face96181f72b0cb214d54877cae8731a79a68cf03e6043",
    "saved_v2": "58c6effe1082ea2190a5b1a4c531f37f21cd24dd7d65d76827abad1c21e100f7",
    "reopened_v2": "953eafc49d099693c6bc58d6fa16a62e12a64c4c1d46dadc82be7630b15fa364",
}
PLACE = {"id", "start_s", "end_s", "at_s"}


@pytest.fixture(scope="module")
def clip() -> bytes:
    return fake_clip(duration_s=3)


@pytest.fixture
def world(monkeypatch, clip):  # noqa: ANN001, ANN201
    built = cutaway_chain.start(monkeypatch)
    phone.allow_editing(monkeypatch)
    phone.stock_photo(built)
    built.store = phone.bucket(monkeypatch)
    phone.read(built)  # the editor was opened, so the draft is the whole edit
    yield built
    cutaway_chain.finish(built)


# ── The two moments ─────────────────────────────────────────────────────────────


def speech_overlay(world, card, take) -> dict:  # noqa: ANN001
    """A clip over the words it illustrates."""
    return {
        "id": "goals",
        "version": 1,
        "kind": "speech_overlay",
        "placement": {"type": "cover"},
        "children": [
            {
                "id": "picture",
                "role": "picture",
                "ref": {"lane": "media_overlays", "row_id": card["id"]},
            },
            {
                "id": "words",
                "role": "caption",
                "ref": {"lane": "caption_cues", "start_s": 8.8, "end_s": 10.8},
            },
        ],
        "sources": [{"role": "speech", "media_id": footage(world), "start_s": 9.8, "end_s": 11.8}],
        "active_take_id": take["id"],
        "takes": [take],
    }


def title_rows(world) -> dict[str, list[dict]]:  # noqa: ANN001
    line = {"role": "generative_intro", "start_s": 0.4, "end_s": 2.9}
    line |= {"position": "custom", "x_frac": 0.5}
    return {
        "text_elements": [
            {**line, "id": "title-1", "text": "Lizbon", "y_frac": 0.3, "size_px": 110},
            {**line, "id": "subtitle-1", "text": "DONDURMA PEŞİNDE", "y_frac": 0.42, "size_px": 48},
        ],
        "sound_effects": [
            {
                **phone.catalog_sound(world),
                "id": "cue-1",
                "label": "Bell",
                "at_s": 0.4,
                "gain": 0.8,
            }
        ],
    }


def illustrated_title(world, card, take) -> dict:  # noqa: ANN001
    """An opening whose words are in two languages over one take."""
    return {
        "id": "opening",
        "version": 1,
        "kind": "illustrated_title",
        "placement": {"type": "cover"},
        "locale": "tr",
        "children": [
            {
                "id": "picture",
                "role": "picture",
                "ref": {"lane": "media_overlays", "row_id": card["id"]},
                "framing": {
                    "portrait": {"zoom": 1.91, "center_x": 0.55, "center_y": 0.52},
                    "landscape": {"zoom": 1.24, "center_x": 0.55, "center_y": 0.44},
                },
            },
            {
                "id": "title",
                "role": "title",
                "ref": {"lane": "text_elements", "row_id": "title-1"},
                "texts": {"en": {"text": "Lisboa"}, "tr": {"text": "Lizbon"}},
            },
            {
                "id": "subtitle",
                "role": "subtitle",
                "ref": {"lane": "text_elements", "row_id": "subtitle-1"},
                "texts": {
                    "en": {"text": "THE GELATO RUN", "size_px": 52.0},
                    "tr": {"text": "DONDURMA PEŞİNDE"},
                },
            },
            {
                "id": "cue",
                "role": "cue",
                "ref": {"lane": "sound_effects", "row_id": "cue-1"},
            },
            {"id": "grade", "role": "grade", "grade": {"contrast": 0.1, "warmth": 0.2}},
        ],
        "sources": [
            {
                "role": "start_frame",
                "media_id": footage(world),
                "start_s": 12.9,
                "end_s": 12.9,
                "sha256": "ab" * 32,
                "framing": {"zoom": 1.91, "center_x": 0.55, "center_y": 0.52},
            }
        ],
        "active_take_id": take["id"],
        "takes": [take],
    }


def cut_effect(**placement) -> dict:  # noqa: ANN003
    return {
        "id": "cut",
        "version": 1,
        "kind": "cut_effect",
        "placement": {
            "type": "cut",
            "left_slot_id": "native-phone-talking-source",
            "right_slot_id": "native-phone-talking-source-1",
            "duration_s": 2.0,
            **placement,
        },
        "children": [{"id": "picture", "role": "picture"}],
    }


def footage(world) -> str:  # noqa: ANN001
    with sync_session() as db:
        plan = db.get(Job, world.edit.job_id).assembly_plan
    return next(iter(takes._media_ids(plan)))


def receipts(world) -> list[dict]:  # noqa: ANN001
    return [takes.take_receipt(operation) for operation in world.operations()]


def by_id(rows: list[dict]) -> dict[str, dict]:
    return {row["id"]: row for row in rows}


@pytest.fixture
def moments(world, monkeypatch):  # noqa: ANN001, ANN201
    """Both groups in the draft, as a build that draws them stores them."""
    phone.switch_on(world, monkeypatch)
    world.make()
    world.make("3 games in a row")
    phone.posters(world)
    goals, opening = receipts(world)
    cards = {effect_groups.take_id_in(card["src_gcs_path"]): card for card in world.cards()}
    world.sent = [
        speech_overlay(world, cards[goals["id"]], goals),
        illustrated_title(world, cards[opening["id"]], opening),
    ]
    world.goals, world.opening = goals, opening
    phone.write(world, **title_rows(world), effect_groups=world.sent)
    return world


def groups(world) -> dict[str, dict]:  # noqa: ANN001
    """Those of the edit the editor opens: the draft, or the saved video past an older one."""
    draft = phone.read(world)
    payload = draft["snapshot"]["editor_payload"] if draft["head_current"] else None
    return by_id(effect_groups.standing(payload, phone.variant(world)))


def rows(world, group: dict) -> dict[str, dict | None]:  # noqa: ANN001
    """The editor's own rows the group names, as the editor opens them."""
    lanes = phone.sections(world)
    return {
        child["id"]: effect_groups.row_of(lanes.get(child["ref"]["lane"]) or [], child["ref"])
        for child in group["children"]
        if "row_id" in (child.get("ref") or {})
    }


def move(world, act, **what):  # noqa: ANN001, ANN003, ANN201
    with sync_session() as db:
        return act(db, world.edit.user_id, world.edit.item_id, **what)


def spent(world) -> tuple[int, int, int]:  # noqa: ANN001
    """Every trace of a paid request: calls to the provider, takes and reservations."""
    with sync_session() as db:
        operations = len(db.scalars(select(GeneratedMediaOperation.id)).all())
        reservations = db.scalar(text("SELECT count(*) FROM ai_cost_reservations"))
    return len(world.fake.submits), operations, reservations


# ── Save, reopen, undo ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("state_version", [1, 2])
def test_both_moments_come_back_whole_after_save_and_reopen(moments, state_version):
    world, stored = moments, groups(moments)
    for sent in world.sent:
        kept = copy.deepcopy(stored[sent["id"]])
        assert kept["placement"].pop("start_s") < kept["placement"].pop("end_s")
        assert kept == EffectGroup.model_validate(sent).model_dump(mode="json", exclude_none=True)
    layers = {key: rows(world, group) for key, group in stored.items()}
    assert all(row is not None for group in layers.values() for row in group.values())
    assert stored["goals"]["placement"] == {
        "type": "cover",
        **{edge: layers["goals"]["picture"][edge] for edge in ("start_s", "end_s")},
    }

    saved = phone.save_edit(
        world,
        state_version=state_version,
        effect_groups=phone.sections(world)["effect_groups"],
    )
    assert saved.status_code == 200, saved.text
    assert by_id(phone.variant(world)["effect_groups"]) == stored
    if state_version == 2:
        assert groups(world) == stored
        reopened = {key: rows(world, group) for key, group in stored.items()}
        for key, layer in layers.items():
            for child, row in layer.items():
                kept = {name: row[name] for name in PLACE & row.keys()}
                assert reopened[key][child].items() >= kept.items()


def test_3_undo_takes_a_new_moment_out_and_brings_a_removed_one_back(moments):
    world, stored = moments, groups(moments)
    layers = {key: rows(world, group) for key, group in stored.items()}
    assert phone.undo(world).status_code == 200
    assert groups(world) == {}  # as it was before the phone stored them
    assert not phone.sections(world).get("text_elements")
    assert phone.undo(world).status_code == 200  # the undo itself
    assert groups(world) == stored

    phone.write(world, effect_groups=None, text_elements=[])
    assert groups(world) == {}
    assert phone.undo(world).status_code == 200
    assert groups(world) == stored
    assert {key: rows(world, group) for key, group in stored.items()} == layers


def test_3_undo_past_a_save_keeps_moments_and_their_rows_together(moments):
    """The draft before a Save belongs to an older render, so the editor opens the saved video."""
    world, stored = moments, groups(moments)
    layers = {key: rows(world, group) for key, group in stored.items()}
    assert phone.save_edit(world).status_code == 200
    phone.write(world, effect_groups=None, text_elements=[])
    for _ in range(2):
        assert phone.undo(world).status_code == 200
        shown = groups(world)
        titled = bool(phone.sections(world).get("text_elements"))
        assert shown == (stored if titled else {})
    assert {key: rows(world, group).keys() for key, group in stored.items()} == {
        key: layer.keys() for key, layer in layers.items()
    }


# ── Projects and builds from before ─────────────────────────────────────────────


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("state_version", [None, 1, 2])
def test_4_a_project_without_moments_is_stored_byte_for_byte(world, monkeypatch, on, state_version):
    if on:
        phone.switch_on(world, monkeypatch)
    opened = phone.read(world)
    assert phone.fingerprint(opened["snapshot"]) == BEFORE_GROUPS["draft"]
    stored = phone.put(world, opened, opened["snapshot"]).json()
    assert stored["snapshot_hash"] == opened["snapshot_hash"]
    assert phone.undo(world).status_code == 200
    assert phone.fingerprint(phone.read(world)["snapshot"]) == BEFORE_GROUPS["draft"]

    cards = opened["snapshot"]["editor_payload"]["sections"]["media_overlays"]
    lanes = {} if state_version is None else {"editor_state_version": state_version}
    assert phone.save(world, media_overlays=cards, **lanes).status_code == 200
    expected = "v2" if state_version == 2 else "v1"
    assert phone.fingerprint(phone.variant(world)) == BEFORE_GROUPS[f"saved_{expected}"]
    assert (
        phone.fingerprint(phone.read(world)["snapshot"])
        == (BEFORE_GROUPS["reopened_v2" if state_version == 2 else "draft"])
    )


@pytest.mark.parametrize("state_version", [None, 1, 2])
@pytest.mark.parametrize("sends", ["nothing", "null", "an old copy"])
def test_1_a_build_that_cannot_draw_moments_keeps_them_on_save(moments, state_version, sends):
    world, stored = moments, groups(moments)
    world.features = phone.OLD_BUILD
    body = {}
    if sends == "null":
        body["effect_groups"] = None
    elif sends == "an old copy":
        body["effect_groups"] = [stored["goals"]]
    assert phone.save_edit(world, state_version=state_version, **body).status_code == 200
    assert by_id(phone.variant(world)["effect_groups"]) == stored


@pytest.mark.parametrize("sends", ["nothing", "null", "an old copy"])
def test_1_a_build_that_cannot_draw_moments_keeps_them_in_the_draft(moments, sends):
    world, stored = moments, groups(moments)
    world.features = phone.OLD_BUILD
    draft = phone.read(world)
    snapshot = copy.deepcopy(draft["snapshot"])
    lanes = snapshot["editor_payload"]["sections"]
    lanes.pop("effect_groups")
    if sends == "null":
        lanes["effect_groups"] = None
    elif sends == "an old copy":
        lanes["effect_groups"] = [{**stored["goals"], "takes": [], "active_take_id": None}]
    assert phone.put(world, draft, snapshot).status_code == 200
    assert groups(world) == stored


def test_1_an_old_build_writes_over_a_draft_from_before_the_save(moments):
    """Undo past the Save that added the moments leaves a draft of the older render. The editor
    opens the saved video instead, and an old build stores what it built from that."""
    world, stored = moments, groups(moments)
    phone.write(world, effect_groups=None)
    assert phone.save_edit(world, effect_groups=list(stored.values())).status_code == 200
    opened = phone.sections(world)
    assert phone.undo(world).status_code == 200
    draft = phone.read(world)
    assert not draft["head_current"]
    assert groups(world) == stored

    world.features = phone.OLD_BUILD
    snapshot = copy.deepcopy(draft["snapshot"])
    snapshot["editor_payload"] = {
        "base_generation": phone.variant_render_baseline(phone.variant(world)),
        "sections": {lane: rows for lane, rows in opened.items() if lane != "effect_groups"},
    }
    assert phone.put(world, draft, snapshot).status_code == 200
    assert phone.read(world)["head_current"]
    assert groups(world) == stored


def test_1_an_empty_timeline_keeps_the_moments_in_its_draft(moments):
    """Every clip deleted: the Save stores a draft and leaves the video as it was."""
    world, stored = moments, groups(moments)
    made = [card for card in phone.sections(world)["media_overlays"] if card["kind"] == "video"]
    assert phone.save_edit(world, media_overlays=made).status_code == 200
    clips = [
        {"slot_id": f"clip-{n}", "clip_index": n, "in_s": 0.0, "duration_s": 5.0, "order": n}
        for n in range(2)
    ]
    world.set_variant(user_timeline={"slots": clips})
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id)
        paths = [source["proxy_path"] for source in job.assembly_plan[PHONE_SOURCES_FIELD]]
        job.all_candidates = {**(job.all_candidates or {}), "clip_paths": paths}
        db.commit()
    world.features = phone.OLD_BUILD
    answer = phone.save(
        world,
        editor_state_version=2,
        timeline_slots=[],
        deletions=[{"kind": "clip", "id": clip["slot_id"]} for clip in clips],
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["editor_state"] == "empty"
    assert groups(world) == stored
    assert by_id(phone.variant(world)["effect_groups"]) == stored


def test_1_a_phone_that_leaves_the_key_out_changes_no_moment(moments):
    stored = groups(moments)
    answer = phone.save_edit(moments)
    assert answer.status_code == 200, answer.text
    assert groups(moments) == stored
    cleared = phone.save_edit(moments, effect_groups=None)
    assert cleared.status_code == 200, cleared.text
    assert "effect_groups" not in phone.variant(moments)
    assert groups(moments) == {}


# ── The row wins ────────────────────────────────────────────────────────────────


def test_5_an_old_build_moves_a_card_and_rewrites_a_title(moments):
    world, stored = moments, groups(moments)
    world.features = phone.OLD_BUILD
    lanes = phone.sections(world)
    card = effect_groups.picture(stored["goals"])["ref"]["row_id"]
    for row in lanes["media_overlays"]:
        if row["id"] == card:
            row["start_s"], row["end_s"] = 9.0, 10.5
    lanes["text_elements"][0]["text"] = "Lizbon!"
    phone.write(world, media_overlays=lanes["media_overlays"], text_elements=lanes["text_elements"])
    after = groups(world)
    assert after["goals"]["placement"] == {"type": "cover", "start_s": 9.0, "end_s": 10.5}
    title = by_id(after["opening"]["children"])["title"]
    assert title["texts"] == {"en": {"text": "Lisboa"}, "tr": {"text": "Lizbon!"}}
    assert after["opening"]["takes"] == stored["opening"]["takes"]


@pytest.mark.parametrize("copies", [("flat",), ("sections",), ("flat", "sections")])
def test_5_the_record_follows_the_row_the_editor_uses(moments, copies):
    """A draft chat wrote holds a lane twice, and a writer may change one copy only. The chat's
    projection is the judge: the record says what its row says."""
    from app.services.kria_editor_ops import project_editor_draft
    from tests.kria import scene_set_chain as chain

    world = moments
    draft = phone.read(world)
    snapshot = copy.deepcopy(draft["snapshot"])
    payload = snapshot["editor_payload"]
    ref = effect_groups.picture(groups(world)["goals"])["ref"]
    moved = copy.deepcopy(payload["media_overlays"])
    effect_groups.row_of(moved, ref).update(start_s=9.0, end_s=10.5)
    if "flat" in copies:
        payload["media_overlays"] = moved
    if "sections" in copies:
        payload["sections"]["media_overlays"] = moved
    assert phone.put(world, draft, snapshot).status_code == 200

    with sync_session() as db:
        job = db.get(Job, world.edit.job_id)
        head = chain.head(world.edit).snapshot_json["editor_payload"]
        edit = project_editor_draft(job.assembly_plan["variants"][0], head, job)
    card = effect_groups.row_of(edit["media_overlays"], ref)
    assert card["start_s"] == (9.0 if "flat" in copies else 8.8)
    for group in (by_id(edit["effect_groups"])["goals"], groups(world)["goals"]):
        assert group["active_take_id"] == effect_groups.take_id_in(card["src_gcs_path"])
        assert [group["placement"][edge] for edge in ("start_s", "end_s")] == [
            card["start_s"],
            card["end_s"],
        ]


def test_5_a_deleted_layer_returns_to_its_moment_with_undo(moments):
    world, stored = moments, groups(moments)
    card = effect_groups.picture(stored["goals"])["ref"]["row_id"]
    world.edit_draft({"op": "remove_overlay", "overlay_index": world.card_index(card)})
    assert "active_take_id" not in groups(world)["goals"]
    assert groups(world)["opening"] == stored["opening"]
    assert phone.undo(world).status_code == 200
    assert groups(world) == stored


def test_5_the_creators_own_picture_is_nobodys_take(moments):
    world = moments
    photo = next(
        row
        for row in phone.sections(world)["media_overlays"]
        if effect_groups.take_id_in(row["src_gcs_path"]) is None
    )
    lanes = phone.sections(world)
    card = effect_groups.picture(groups(world)["goals"])["ref"]["row_id"]
    for row in lanes["media_overlays"]:
        if row["id"] == card:
            row.update(kind="image", src_gcs_path=photo["src_gcs_path"])
    phone.write(world, media_overlays=lanes["media_overlays"])
    after = groups(world)["goals"]
    assert "active_take_id" not in after
    assert after["takes"] == [world.goals]


def test_5_a_save_drops_a_moment_whose_every_layer_was_deleted(moments):
    world = moments
    lanes = phone.sections(world)
    card = effect_groups.picture(groups(world)["goals"])["ref"]["row_id"]
    kept = [row for row in lanes["media_overlays"] if row["id"] != card]
    world.features = phone.OLD_BUILD
    assert phone.save_edit(world, media_overlays=kept).status_code == 200
    assert set(by_id(phone.variant(world)["effect_groups"])) == {"opening"}


def test_2_a_chat_edit_from_the_phones_unsaved_lanes_keeps_the_moments_to_the_video(moments):
    from app.routes.generative_jobs import EditorCommitRequest
    from app.services.kria_editor_ops import (
        editor_payload_dump,
        merge_editor_draft,
        resolve_editor_base,
    )
    from tests.kria import scene_set_chain as chain

    world, stored = moments, groups(moments)
    shown = phone.sections(world)
    lanes = {lane: shown[lane] for lane in phone.EDIT_LANES}
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id)
        saved = job.assembly_plan["variants"][0]
        generation = phone.variant_render_baseline(saved)
        state = {
            "base_generation": generation,
            "lanes": {**lanes, "effect_groups": []},
            "draft_revision": 10_000,
        }
        base = resolve_editor_base(job, saved, chain.head(world.edit), state)
    assert base.source == "client_state"
    assert by_id(base.projected["effect_groups"]) == stored
    change = editor_payload_dump(
        EditorCommitRequest(base_generation=generation, title="Two weeks in Lisbon")
    )
    world.put_back(merge_editor_draft(base.prior_payload, change))
    assert groups(world) == stored

    world.features = phone.OLD_BUILD
    assert phone.save_from_chat(world) is not None
    assert by_id(phone.variant(world)["effect_groups"]) == stored
    assert groups(world) == stored


# ── Whose media ─────────────────────────────────────────────────────────────────


def _foreign_take(world, kind: str) -> dict:  # noqa: ANN001
    mine = world.goals
    if kind == "wrong checksum":
        return {**mine, "sha256": "0" * 64}
    if kind == "another Visual":
        return {**mine, "asset_id": world.opening["asset_id"]}
    with sync_session() as db:
        operation = db.get(GeneratedMediaOperation, uuid.UUID(world.opening["id"]))
        if kind == "not finished":
            operation.state = "rendering"
        else:
            other = _another_post(db, world, same_owner=kind == "another post of hers")
            operation.user_id, operation.plan_item_id = other
        db.commit()
    return world.opening


def _another_post(db, world, *, same_owner: bool) -> tuple[uuid.UUID, uuid.UUID]:  # noqa: ANN001
    from app.models import ContentPlan, Persona, PlanItem, User

    item = db.get(PlanItem, world.edit.item_id)
    plan = db.get(ContentPlan, item.content_plan_id)
    owner = world.edit.user_id
    if not same_owner:
        user = User(id=uuid.uuid4(), email=f"{uuid.uuid4()}@example.test")
        db.add(user)
        db.flush()
        owner = user.id
        persona = Persona(user_id=owner, persona_status="ready", persona={})
        db.add(persona)
        db.flush()
        plan = ContentPlan(user_id=owner, persona_id=persona.id, horizon_days=7)
        db.add(plan)
        db.flush()
    other = PlanItem(content_plan_id=plan.id, day_index=2, position=99, theme="Other", idea="Other")
    db.add(other)
    db.flush()
    return owner, other.id


@pytest.mark.parametrize("how", ["draft", "save"])
@pytest.mark.parametrize(
    "kind",
    [
        "wrong checksum",
        "another Visual",
        "not finished",
        "another post of hers",
        "another creator",
        "footage",
        "footage of another post of hers",
    ],
)
def test_7_media_that_is_not_this_posts_is_refused(world, monkeypatch, how, kind):
    phone.switch_on(world, monkeypatch)
    world.make()
    world.make("3 games in a row")
    phone.posters(world)
    world.goals, world.opening = receipts(world)
    card = next(row for row in world.cards() if world.goals["id"] in row["src_gcs_path"])
    group = speech_overlay(world, card, world.goals)
    if kind == "footage":
        group["sources"][0]["media_id"] = str(uuid.uuid4())
    elif kind == "footage of another post of hers":
        with sync_session() as db:
            visual = db.get(PlanItemAsset, uuid.UUID(world.opening["asset_id"]))
            _, visual.plan_item_id = _another_post(db, world, same_owner=True)
            db.commit()
        group["sources"][0]["media_id"] = world.opening["asset_id"]
    else:
        take = _foreign_take(world, kind)
        group = {**group, "takes": [take], "active_take_id": take["id"]}
    before = phone.read(world)
    if how == "draft":
        snapshot = copy.deepcopy(before["snapshot"])
        snapshot["editor_payload"]["sections"]["effect_groups"] = [group]
        answer = phone.put(world, before, snapshot)
    else:
        cards = phone.sections(world)["media_overlays"]
        answer = phone.save(world, media_overlays=cards, effect_groups=[group])
    assert answer.status_code == 422, answer.text
    assert "effect_group_foreign_media" in answer.text
    assert phone.read(world)["snapshot_hash"] == before["snapshot_hash"]
    assert "effect_groups" not in phone.variant(world)


def test_9_a_takes_facts_stay_the_servers(moments):
    world, stored = moments, groups(moments)
    sent = copy.deepcopy(list(stored.values()))
    sent[0]["takes"][0].update(approved_digest="mine", prompt_version="mine", parent_revision=1)
    sent[1]["takes"], sent[1]["active_take_id"] = [], None
    phone.write(world, effect_groups=sent)
    assert groups(world) == stored


@pytest.mark.parametrize(
    "broken",
    [
        {"active_take_id": "nobody"},
        {"surprise": True},
        {"kind": "cut_effect"},
        {"children": []},
        {"version": 2},
    ],
)
def test_a_record_that_does_not_hold_together_is_refused(moments, broken):
    world = moments
    draft = phone.read(world)
    snapshot = copy.deepcopy(draft["snapshot"])
    snapshot["editor_payload"]["sections"]["effect_groups"][0].update(broken)
    answer = phone.put(world, draft, snapshot)
    assert answer.status_code == 422, answer.text
    assert "effect_group_" in answer.text


def test_14_two_moments_cannot_name_the_same_row(moments):
    world = moments
    draft = phone.read(world)
    snapshot = copy.deepcopy(draft["snapshot"])
    first, second = snapshot["editor_payload"]["sections"]["effect_groups"]
    effect_groups.picture(second)["ref"] = dict(effect_groups.picture(first)["ref"])
    answer = phone.put(world, draft, snapshot)
    assert answer.status_code == 422, answer.text
    assert "effect_group_invalid" in answer.text


@pytest.mark.parametrize(
    "start", ["soon", True, float("nan"), None, float("inf"), 10**400, -1, 86_401]
)
def test_a_time_that_is_no_number_leaves_the_record_as_it_was(start):
    group = {
        "id": "g",
        "version": 1,
        "placement": {"type": "cover", "start_s": 1.0, "end_s": 3.0},
        "children": [
            {
                "id": "picture",
                "role": "picture",
                "ref": {"lane": "media_overlays", "row_id": "card"},
            }
        ],
    }
    lanes = {"media_overlays": [{"id": "card", "start_s": start, "end_s": 4}]}
    (stored,) = effect_groups.settled([group], lanes.get)
    assert stored["placement"] == {"type": "cover", "start_s": 1.0, "end_s": 4.0}


# ── Takes ───────────────────────────────────────────────────────────────────────


def _full(world) -> list[dict]:  # noqa: ANN001
    """A list with no room left, over the moment's own take."""
    own = world.goals
    more = [{**own, "id": f"old-{n}", "asset_id": f"visual-{n}"} for n in range(39)]
    return [own, *more]


@pytest.mark.parametrize("gone", ["dropped from a full list", "its Visual was deleted"])
def test_a_phone_with_an_older_copy_still_saves_when_a_take_is_gone(moments, gone):
    world = moments
    second = phone_take(world)
    stored = _full(world) if gone == "dropped from a full list" else [world.goals]
    if gone == "its Visual was deleted":
        assert phone.delete_visual(world, second["asset_id"]).status_code < 300
    _store_takes(world, stored)
    old = groups(world)["goals"]
    for state in ("rejected", "accepted"):
        sent = [{**old, "takes": [*old["takes"][:39], {**second, "state": state}]}]
        sent += [group for key, group in groups(world).items() if key != "goals"]
        answer = phone.save_edit(world, effect_groups=sent)
        assert answer.status_code == 200, answer.text
        assert by_id(phone.variant(world)["effect_groups"])["goals"]["takes"] == old["takes"]


def test_a_foreign_take_is_still_refused_when_the_list_is_full(moments):
    world = moments
    _store_takes(world, _full(world))
    old = groups(world)["goals"]
    stranger = {**world.goals, "id": str(uuid.uuid4()), "state": "rejected"}
    answer = phone.save_edit(
        world, effect_groups=[{**old, "takes": [*old["takes"][:39], stranger]}]
    )
    assert answer.status_code == 422, answer.text


def phone_take(world) -> dict:  # noqa: ANN001
    """The receipt of a second finished take for the first moment."""
    with sync_session() as db:
        operation = db.get(GeneratedMediaOperation, uuid.UUID(world.goals["id"]))
        cutaway_id = operation.request_metadata["cutaway"]["id"]
    known = {row["id"] for row in receipts(world)}
    world.another(cutaway_id)
    phone.posters(world)
    return next(row for row in receipts(world) if row["id"] not in known)


def _store_takes(world, listed: list[dict]) -> None:  # noqa: ANN001
    with sync_session() as db:
        head = db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == world.edit.item_id, CreatorEditDraft.is_head.is_(True)
            )
        )
        snapshot = copy.deepcopy(head.snapshot_json)
        for group in effect_groups.payload_groups(snapshot["editor_payload"]):
            if group["id"] == "goals":
                group["takes"] = listed
        head.snapshot_json = snapshot
        db.commit()


@pytest.mark.parametrize("state", ["rejected", "accepted"])
def test_the_take_list_stays_within_what_a_record_may_hold(state):
    from types import SimpleNamespace

    operation = SimpleNamespace(
        id=uuid.uuid4(),
        asset_id=uuid.uuid4(),
        content_sha256="a" * 64,
        original_sha256=None,
        duration_s=3.0,
        model="m",
        approved_digest="d",
        request_metadata={},
    )
    old = [{"id": f"t{n}", "state": "accepted"} for n in range(40)]
    old[1]["state"] = old[5]["state"] = state
    opened = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda _query: operation),
        owner_id=uuid.uuid4(),
        item_id=uuid.uuid4(),
        group={"takes": list(old)},
    )
    if state == "accepted":
        with pytest.raises(takes.GroupRefused, match="too_many_takes"):
            takes._the_take(opened, str(operation.id))
        assert opened.group["takes"] == old
        return
    takes._the_take(opened, str(operation.id))
    kept = [take["id"] for take in opened.group["takes"]]
    assert len(kept) == 40 and "t1" not in kept and "t5" in kept and kept[-1] == str(operation.id)


def test_8_every_take_move_is_free_and_undoable(moments):
    world, stored = moments, groups(moments)
    layers = rows(world, stored["goals"])
    world.another(world.every_cutaway()[0]["cutaway_id"])
    assert groups(world) == stored  # the finished take is a candidate, not the picture
    assert rows(world, stored["goals"]) == layers
    first = world.goals["id"]
    second = next(
        str(op.id) for op in world.operations() if str(op.id) not in (first, world.opening["id"])
    )
    paid = spent(world)

    assert move(world, takes.accept_take, group_id="goals", take_id=second) is None
    swapped = groups(world)["goals"]
    assert swapped["active_take_id"] == second
    assert [take["id"] for take in swapped["takes"]] == [first, second]
    shown = rows(world, swapped)["picture"]
    assert second in shown["src_gcs_path"]
    assert {**shown, "src_gcs_path": layers["picture"]["src_gcs_path"]} == layers["picture"]

    assert move(world, takes.accept_take, group_id="goals", take_id=first) is None
    assert rows(world, groups(world)["goals"]) == layers
    assert move(world, takes.reject_take, group_id="goals", take_id=second) is None
    assert by_id(groups(world)["goals"]["takes"])[second]["state"] == "rejected"

    assert move(world, takes.remove_take, group_id="goals") is None
    out = groups(world)["goals"]
    assert "active_take_id" not in out and rows(world, out)["picture"] is None
    assert move(world, takes.accept_take, group_id="goals", take_id=first) is None
    back = groups(world)["goals"]
    assert back["active_take_id"] == first and "held" not in effect_groups.picture(back)
    assert rows(world, back) == layers

    assert groups(world)["opening"] == stored["opening"]
    assert phone.undo(world).status_code == 200
    assert "active_take_id" not in groups(world)["goals"]
    assert spent(world) == paid


def _stretch(world, end_s: float, **changes) -> None:  # noqa: ANN001, ANN003
    """The creator makes the first moment's card longer."""
    cards = phone.sections(world)["media_overlays"]
    row = effect_groups.row_of(cards, effect_groups.picture(groups(world)["goals"])["ref"])
    row.update(end_s=end_s, **changes)
    phone.write(world, media_overlays=cards)


def test_a_take_comes_back_after_its_card_was_deleted_by_hand(moments):
    world, stored = moments, groups(moments)
    card = effect_groups.picture(stored["goals"])["ref"]["row_id"]
    world.edit_draft({"op": "remove_overlay", "overlay_index": world.card_index(card)})
    assert move(world, takes.accept_take, group_id="goals", take_id=world.goals["id"]) is None
    assert groups(world) == stored
    back = rows(world, stored["goals"])["picture"]
    assert back["display_mode"] == "fullscreen" and back["kind"] == "video"


def test_a_take_shorter_than_its_card_shortens_the_card(moments):
    world = moments
    _stretch(world, 13.0)
    assert move(world, takes.remove_take, group_id="goals") is None
    assert move(world, takes.accept_take, group_id="goals", take_id=world.goals["id"]) is None
    after = groups(world)["goals"]
    assert after["placement"] == {"type": "cover", "start_s": 8.8, "end_s": 10.8}
    assert rows(world, after)["picture"]["end_s"] == 10.8


def test_no_take_moves_while_the_chat_is_busy(moments, monkeypatch):
    world, drafts = moments, moments.drafts()
    monkeypatch.setattr("app.services.intent_review_fence.thread_busy", lambda *_a, **_k: True)
    assert move(world, takes.remove_take, group_id="goals") == "busy"
    assert move(world, takes.reject_take, group_id="opening", take_id=world.goals["id"]) == "busy"
    assert world.drafts() == drafts


def test_a_scene_that_is_a_part_of_the_video_is_not_swapped_or_taken_out(moments):
    """Its place in the timeline is not a card's, so `accept_take` could not bring it back."""
    world = moments
    _stretch(world, 10.8, display_mode="segment")
    drafts = world.drafts()
    for act, what in (
        (takes.accept_take, {"take_id": world.opening["id"]}),
        (takes.remove_take, {}),
    ):
        with pytest.raises(takes.GroupRefused) as refused:
            move(world, act, group_id="goals", **what)
        assert refused.value.code == "picture_unsupported"
    assert world.drafts() == drafts


def test_a_card_the_editor_cannot_show_changes_nothing(moments):
    """Another full-screen card took the place while the take was out."""
    world = moments
    assert move(world, takes.remove_take, group_id="goals") is None
    cards = phone.sections(world)["media_overlays"]
    other = effect_groups.picture(groups(world)["opening"])["ref"]
    effect_groups.row_of(cards, other).update(start_s=8.8, end_s=10.8)
    phone.write(world, media_overlays=cards)
    drafts = world.drafts()
    with pytest.raises(PlacementRefused):
        move(world, takes.accept_take, group_id="goals", take_id=world.goals["id"])
    assert world.drafts() == drafts


def test_14_one_moments_change_and_its_undo_leave_the_other_alone(moments):
    world, stored = moments, groups(moments)
    others = rows(world, stored["opening"])
    assert move(world, takes.remove_take, group_id="goals") is None
    assert groups(world)["opening"] == stored["opening"]
    phone.write(
        world,
        text_elements=[
            {**row, "x_frac": 0.4} if row["id"] == "title-1" else row
            for row in phone.sections(world)["text_elements"]
        ],
    )
    assert move(world, takes.accept_take, group_id="goals", take_id=world.goals["id"]) is None
    assert groups(world)["goals"] == stored["goals"]
    after = rows(world, groups(world)["opening"])
    assert after == {**others, "title": {**others["title"], "x_frac": 0.4}}


def test_6_a_moment_is_rebuilt_after_the_providers_link_has_expired(moments, monkeypatch):
    from app.services.generated_media_admission import cleanup_expired_generated_media

    world, stored = moments, groups(moments)
    record = json.dumps(stored)
    for address in ("http", "gs://", "users/", "fal.run", "fal.media"):
        assert address not in record
    with sync_session() as db:
        for operation in db.scalars(
            select(GeneratedMediaOperation).where(
                GeneratedMediaOperation.plan_item_id == world.edit.item_id
            )
        ):
            operation.fal_status_url = operation.fal_response_url = operation.fal_cancel_url = None
            operation.expires_at = datetime.now(UTC) - timedelta(days=30)
        db.commit()
        cleanup_expired_generated_media(db)
    paid = spent(world)
    monkeypatch.setattr(fal_transport, "_http_client", lambda: pytest.fail("asked the provider"))
    assert move(world, takes.remove_take, group_id="goals") is None
    assert move(world, takes.accept_take, group_id="goals", take_id=world.goals["id"]) is None
    assert groups(world) == stored
    shown = rows(world, stored["goals"])["picture"]["src_gcs_path"]
    assert shown in world.store.objects
    assert spent(world) == paid


def test_a_take_deleted_from_visuals_cannot_come_back(moments):
    world = moments
    assert move(world, takes.remove_take, group_id="goals") is None
    world.forget_visual(world.goals)
    drafts = world.drafts()
    with pytest.raises(takes.GroupRefused) as refused:
        move(world, takes.accept_take, group_id="goals", take_id=world.goals["id"])
    assert refused.value.code == "take_unavailable"
    assert world.drafts() == drafts


# ── The switch, later versions, cuts and addresses ──────────────────────────────


def test_10_switched_off_no_moment_is_added_and_none_is_lost(moments, monkeypatch):
    world, stored = moments, groups(moments)
    monkeypatch.setattr(settings, "effect_groups_enabled", False)
    added = {**copy.deepcopy(stored["goals"]), "id": "another"}
    phone.write(world, effect_groups=[*stored.values(), added])
    assert groups(world) == stored
    phone.write(world, effect_groups=None)
    assert groups(world) == stored
    with pytest.raises(takes.GroupRefused) as refused:
        move(world, takes.remove_take, group_id="goals")
    assert refused.value.code == "effect_groups_disabled"


def test_11_a_record_of_a_later_version_is_kept_and_never_edited(moments):
    world, stored = moments, groups(moments)
    later = {"id": "goals", "version": 2, "layers": {"new": ["shape"]}}
    world.set_variant(effect_groups=[later, stored["opening"]], render_generation_id="later")
    lanes = phone.sections(world) if phone.read(world)["head_current"] else {}
    assert lanes == {}  # the open draft belongs to the render before
    answer = phone.save(world, editor_state_version=2, title="Still mine")
    assert answer.status_code == 200, answer.text
    assert groups(world)["goals"] == later
    draft = phone.read(world)
    snapshot = copy.deepcopy(draft["snapshot"])
    snapshot["editor_payload"]["sections"]["effect_groups"][0]["layers"] = {}
    assert "effect_group_version" in phone.put(world, draft, snapshot).text
    with pytest.raises(takes.GroupRefused) as refused:
        move(world, takes.remove_take, group_id="goals")
    assert refused.value.code == "effect_group_version"


def test_an_effect_on_a_cut_is_kept_without_a_take_or_a_time(moments):
    """What KRI-1827 needs from the record: a placeholder, its length, balance and bypass."""
    world, stored = moments, groups(moments)
    world.sent = [*stored.values(), cut_effect()]
    phone.write(world, effect_groups=world.sent)
    placed = groups(world)["cut"]
    assert placed["placement"] == {**cut_effect()["placement"], "balance": 0.5, "bypassed": False}
    assert "active_take_id" not in placed
    changed = {**placed, "placement": {**placed["placement"], "bypassed": True, "balance": 0.25}}
    answer = phone.save_edit(world, effect_groups=[*stored.values(), changed])
    assert answer.status_code == 200, answer.text
    assert groups(world) == {**stored, "cut": changed}
    assert move(world, takes.accept_take, group_id="cut", take_id=world.goals["id"]) is None
    assert groups(world)["cut"]["active_take_id"] == world.goals["id"]
    assert move(world, takes.remove_take, group_id="cut") is None
    assert "active_take_id" not in groups(world)["cut"]


def test_12_a_new_speech_cut_moves_the_moment_with_its_card(moments, monkeypatch):
    from app.tasks import generative_build
    from tests.tasks import test_speech_cut_rerender as speech_cut

    world = moments
    assert phone.save_edit(world).status_code == 200
    saved = {**phone.variant(world), "silence_cut": {"removed": [], "original_duration_s": 40.0}}
    job = speech_cut._inflight_job(attempt_id="winner")
    job.assembly_plan["speech_cut_previous_variant"] = saved
    monkeypatch.setattr(generative_build, "_sync_session", lambda: speech_cut._Session(job))
    pause = {"start_s": 5.0, "end_s": 6.0, "reason": "retake_review"}
    rendered = generative_build._merge_speech_cut_prior_state(
        str(world.edit.job_id),
        {
            "variant_id": phone.VARIANT,
            "rank": 1,
            "text_mode": "none",
            "ok": True,
            "silence_cut": {"removed": [pause], "original_duration_s": 40.0},
        },
        expected_operation_id="operation-a",
        expected_attempt_id="winner",
    )
    finished = {}
    monkeypatch.setattr(
        generative_build,
        "_set_status",
        lambda _job, _status, extra_plan=None, **_kwargs: finished.update(extra_plan) or True,
    )
    generative_build._finalize_job(str(world.edit.job_id), [rendered])
    cut = finished["variants"][0]

    before, after = by_id(saved["effect_groups"]), by_id(cut["effect_groups"])
    for edge in ("start_s", "end_s"):
        assert after["goals"]["placement"][edge] == pytest.approx(
            before["goals"]["placement"][edge] - 1.0
        )
        card = effect_groups.row_of(
            cut["media_overlays"], effect_groups.picture(after["goals"])["ref"]
        )
        assert card[edge] == after["goals"]["placement"][edge]
    assert after["goals"]["takes"] == before["goals"]["takes"]
    assert after["opening"]["takes"] == before["opening"]["takes"]


@pytest.mark.parametrize(
    "address",
    [
        {"src_gcs_path": "a"},
        {"note": "https://fal.media/x.mp4"},
        {"nested": {"preview_url": "x"}},
        {"note": "users/1/plan/2/pool/3.mp4"},
    ],
)
def test_13_a_link_or_a_path_is_refused(moments, address):
    world, stored = moments, groups(moments)
    draft = phone.read(world)
    snapshot = copy.deepcopy(draft["snapshot"])
    sent = copy.deepcopy(list(stored.values()))
    effect_groups.picture(sent[0])["held"] = {"start_s": 1.0, "end_s": 2.0, **address}
    snapshot["editor_payload"]["sections"]["effect_groups"] = sent
    assert "effect_group_invalid" in phone.put(world, draft, snapshot).text


# ── Files ───────────────────────────────────────────────────────────────────────


def test_15_accepted_takes_keep_their_files_and_a_rejected_one_does_not(moments):
    world = moments
    world.another(world.every_cutaway()[0]["cutaway_id"])
    by_take = {str(op.id): op for op in world.operations()}
    first = by_take[world.goals["id"]]
    known = {world.goals["id"], world.opening["id"]}
    second = next(op for key, op in by_take.items() if key not in known)
    move(world, takes.reject_take, group_id="goals", take_id=str(second.id))
    move(world, takes.remove_take, group_id="goals")
    with sync_session() as db:  # no earlier revision is left: only the record names the takes
        for draft in db.scalars(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == world.edit.item_id,
                CreatorEditDraft.is_head.is_(False),
            )
        ):
            draft.snapshot_json = None
        db.commit()
    assert first.output_path not in json.dumps(phone.read(world))

    assert phone.delete_visual(world, first.asset_id).status_code == 409
    assert phone.sweep_take_folder(first.id) == "pending"
    assert {first.output_path, first.original_path} <= set(world.store.objects)
    assert phone.sweep_take_folder(second.id) == "completed"
    assert not {second.output_path, second.original_path} & set(world.store.objects)
