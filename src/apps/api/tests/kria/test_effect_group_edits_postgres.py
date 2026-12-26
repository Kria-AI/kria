"""One part of a generated moment is changed on its own (KRI-1819), on real Postgres through the
phone's own requests. The numbers are the ones of "What can go wrong" in
docs/pipelines/video-groups.md, written before the code.
"""

# ruff: noqa: F811 - the fixtures come from the suite of the moments themselves
from __future__ import annotations

import uuid

import pytest

from app.config import settings
from app.database import sync_session
from app.models import GeneratedMediaOperation
from app.services import effect_group_edits, effect_groups
from tests.kria import effect_group_chain as phone
from tests.kria.test_effect_groups_postgres import (  # noqa: F401 - fixtures
    by_id,
    clip,
    groups,
    moments,
    rows,
    spent,
    world,
)
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)


def url(world, path: str = "") -> str:  # noqa: ANN001
    return f"/plan-items/{world.edit.item_id}/effect-groups{path}"


def listing(world) -> dict:  # noqa: ANN001
    answer = world.http("GET", url(world))
    assert answer.status_code == 200, answer.text
    return answer.json()


def seen(listed: dict) -> dict:
    return {key: listed[key] for key in ("draft_revision", "base_generation")}


def patch(world, part: str, change: dict, at: dict | None = None):  # noqa: ANN001, ANN201
    group, child = part.split("/")
    body = {**seen(at or listing(world)), "patch": change}
    return world.http("PATCH", url(world, f"/{group}/children/{child}"), json=body)


def ok(answer) -> dict:  # noqa: ANN001
    assert answer.status_code == 200, answer.text
    return answer.json()


def refused(answer, status: int) -> dict:  # noqa: ANN001
    assert answer.status_code == status, answer.text
    assert answer.json()["detail"]["message"]
    return answer.json()["detail"]


def decide(world, group: str, take: str, how: str, at: dict | None = None):  # noqa: ANN001, ANN201
    path = f"/{group}/takes/{take}/{how}"
    return world.http("POST", url(world, path), json=seen(at or listing(world)))


def undo_group(world, group: str, at: dict | None = None):  # noqa: ANN001, ANN201
    return world.http("POST", url(world, f"/{group}/undo"), json=seen(at or listing(world)))


def part(listed: dict, name: str) -> dict:
    group, child = name.split("/")
    held = next(g for g in listed["groups"] if g["group_id"] == group)
    return next(c for c in held["children"] if c["child_id"] == child)


def values(listed: dict, name: str) -> dict:
    return {key: field["value"] for key, field in part(listed, name)["fields"].items()}


def everything(world) -> dict:  # noqa: ANN001
    """The whole edit, row by row, as a Save would store it."""
    from app.services.kria_editor_undo import _canon

    lanes = phone.sections(world)
    told = {}
    for lane in phone.EDIT_LANES:
        for row in lanes.get(lane) or []:
            told[lane, row["id"]] = _canon(lane, [row])
    for group in groups(world).values():
        for child in group["children"]:
            told["record", f"{group['id']}/{child['id']}"] = child
        told["record", group["id"]] = (group["placement"], group["takes"])
    return told


def changed(before: dict, after: dict) -> set:
    return {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}


def another_take(world, shown: str) -> str:  # noqa: ANN001
    """A second finished clip for the card that shows ``shown``."""
    with sync_session() as db:
        operation = db.get(GeneratedMediaOperation, uuid.UUID(shown))
        cutaway_id = operation.request_metadata["cutaway"]["id"]
    known = {str(op.id) for op in world.operations()}
    world.another(cutaway_id)
    phone.posters(world)
    return next(str(op.id) for op in world.operations() if str(op.id) not in known)


@pytest.fixture
def drawn(monkeypatch):  # noqa: ANN001, ANN201
    """As it will be once a render lane draws a moment's framing and grade (KRI-1828)."""
    monkeypatch.setattr(effect_group_edits, "NOT_DRAWN", frozenset())


# ── The inspector ───────────────────────────────────────────────────────────────


def test_17_the_inspector_lists_every_field_of_every_part(moments):
    world = moments
    listed, paid = listing(world), spent(world)
    assert [g["group_id"] for g in listed["groups"]] == ["goals", "opening"]
    names = {frozenset(c["fields"]) for g in listed["groups"] for c in g["children"]}
    assert len(names) == 1  # one table, so the phone never meets a part it cannot draw
    title = part(listed, "opening/title")["fields"]
    assert title["text"] == {"edit": "local", "value": "Lizbon", "reason": None}
    assert title["texts"]["value"] == {"en": {"text": "Lisboa"}, "tr": {"text": "Lizbon"}}
    assert (title["x_frac"]["value"], title["y_frac"]["value"]) == (0.5, 0.3)
    assert title["gain"] == {"edit": "unavailable", "value": None, "reason": "not_this_layer"}
    picture = part(listed, "opening/picture")["fields"]
    assert picture["image"]["edit"] == "new_take"
    assert picture["x_frac"]["reason"] == "full_screen"
    assert part(listed, "opening/cue")["fields"]["gain"]["value"] == 0.8
    warmth = part(listed, "opening/grade")["fields"]["warmth"]
    assert warmth == {"edit": "unavailable", "value": 0.2, "reason": "not_drawn"}
    framing = picture["framing"]
    assert (framing["edit"], framing["reason"]) == ("unavailable", "not_drawn")
    assert title["framing"]["reason"] == "not_this_layer"
    opening = listed["groups"][1]
    assert [t["state"] for t in opening["takes"]] == ["active"]
    assert opening["new_take"]["cutaway_id"]
    assert listed["locks"] == []
    assert spent(world) == paid


PATCHES = [
    ("opening/title", {"x_frac": 0.4, "y_frac": 0.6}, {("text_elements", "title-1")}),
    (
        "opening/title",
        {"text": "Porto"},
        {("text_elements", "title-1"), ("record", "opening/title")},
    ),
    ("opening/title", {"texts": {"en": {"text": "Porto"}}}, {("record", "opening/title")}),
    ("opening/title", {"texts": {"de": {"text": "Lissabon"}}}, {("record", "opening/title")}),
    (
        "opening/subtitle",
        {"size_px": 60, "color": "#FF8800", "font_family": "Inter"},
        {("text_elements", "subtitle-1"), ("record", "opening/subtitle")},  # Turkish's own size
    ),
    ("opening/subtitle", {"start_s": 0.8, "end_s": 2.5}, {("text_elements", "subtitle-1")}),
    ("opening/cue", {"gain": 0.0}, {("sound_effects", "cue-1")}),
    ("opening/cue", {"at_s": 1.0}, {("sound_effects", "cue-1")}),
    ("opening/grade", {"warmth": -0.5}, {("record", "opening/grade")}),
    (
        "opening/picture",
        {"framing": {"portrait": {"zoom": 2.5}}},
        {("record", "opening/picture")},
    ),
]


@pytest.mark.parametrize("version", [1, 2])
def test_16_18_a_change_moves_only_the_part_it_names_and_pays_nothing(moments, drawn, version):
    world, paid = moments, spent(moments)
    for name, change, moved in PATCHES:
        before = everything(world)
        listed = ok(patch(world, name, change))
        assert changed(before, everything(world)) == moved, (name, change)
        told = values(listed, name)
        for key, value in change.items():
            if not isinstance(value, dict):
                assert told[key] == value
    subtitle = by_id(groups(world)["opening"]["children"])["subtitle"]["texts"]
    assert {key: wording["size_px"] for key, wording in subtitle.items()} == {"en": 52, "tr": 60}
    grade = by_id(groups(world)["opening"]["children"])["grade"]["grade"]
    assert (grade["contrast"], grade["warmth"]) == (0.1, -0.5)
    framing = values(listing(world), "opening/picture")["framing"]
    assert framing["portrait"] == {"zoom": 2.5, "center_x": 0.55, "center_y": 0.52}
    assert framing["landscape"]["zoom"] == 1.24

    drafted = {name: values(listing(world), name) for name, _, _ in PATCHES}
    saved = phone.save_edit(
        world, state_version=version, effect_groups=phone.sections(world)["effect_groups"]
    )
    assert saved.status_code == 200, saved.text
    assert by_id(phone.variant(world)["effect_groups"])["opening"]["children"][4]["grade"] == grade
    if version == 2:
        assert {name: values(listing(world), name) for name, _, _ in PATCHES} == drafted
    assert spent(world) == paid


def test_16_the_card_moves_and_its_neighbours_stay(moments):
    world, before = moments, everything(moments)
    start = values(listing(world), "goals/picture")["start_s"]
    ok(patch(world, "goals/picture", {"start_s": start + 0.2}))
    moved = changed(before, everything(world))
    card = effect_groups.picture(groups(world)["goals"])["ref"]["row_id"]
    assert moved == {("media_overlays", card), ("record", "goals")}  # its window is the group's


@pytest.mark.parametrize(
    ("name", "change", "code", "fields"),
    [
        ("opening/title", {"gain": 1}, "effect_group_field_unavailable", ["gain"]),
        ("opening/title", {"x_frac": 0.1, "gain": 1}, "effect_group_field_unavailable", ["gain"]),
        ("opening/title", {"nonsense": 1}, "effect_group_field_unavailable", ["nonsense"]),
        ("goals/words", {"start_s": 1}, "effect_group_field_unavailable", ["start_s"]),
        ("opening/picture", {"scale": 0.5}, "effect_group_field_unavailable", ["scale"]),
        ("opening/title", {"x_frac": 1.5}, "effect_group_value_invalid", ["x_frac"]),
        ("opening/title", {"x_frac": True}, "effect_group_value_invalid", ["x_frac"]),
        ("opening/title", {"text": " "}, "effect_group_value_invalid", ["text"]),
        ("opening/title", {"text": "x" * 501}, "effect_group_value_invalid", ["text"]),
        ("opening/title", {"color": "red"}, "effect_group_value_invalid", ["color"]),
        ("opening/title", {"font_family": "Nope"}, "effect_group_value_invalid", ["font_family"]),
        ("opening/title", {"end_s": 0.1}, "effect_group_value_invalid", ["end_s"]),
        ("opening/title", {"end_s": 900}, "effect_group_value_invalid", ["end_s"]),
        ("opening/title", {"visible": "no"}, "effect_group_value_invalid", ["visible"]),
        ("opening/title", {"texts": {"en": "Porto"}}, "effect_group_value_invalid", ["texts"]),
        ("opening/cue", {"gain": 9}, "effect_group_value_invalid", ["gain"]),
        ("opening/grade", {"warmth": 0.4}, "effect_group_not_drawn", ["warmth"]),
        (
            "opening/picture",
            {"framing": {"portrait": {"zoom": 2}}},
            "effect_group_not_drawn",
            ["framing"],
        ),
        (
            "opening/picture",
            {"framing": {"portrait": {"zoom": 2}}, "scale": 0.5},
            "effect_group_field_unavailable",
            ["framing", "scale"],
        ),
    ],
)
def test_17_what_a_part_cannot_do_is_said_and_nothing_is_written(
    moments, name, change, code, fields
):
    world, drafts, before = moments, moments.drafts(), everything(moments)
    told = refused(patch(world, name, change), 422)
    assert (told["code"], told["fields"]) == (code, fields)
    assert (world.drafts(), everything(world)) == (drafts, before)


def test_18_new_pixels_are_offered_with_a_price_and_never_made(moments):
    world, paid, drafts = moments, spent(moments), moments.drafts()
    told = refused(patch(world, "opening/picture", {"image": "a beach"}), 409)
    assert told["code"] == "effect_group_needs_new_take"
    assert (spent(world), world.drafts()) == (paid, drafts)
    cutaway_id = listing(world)["groups"][1]["new_take"]["cutaway_id"]
    offer = world.ok("/quote", {"cutaway_id": cutaway_id})
    assert offer["digest"]
    assert spent(world)[:2] == paid[:2]


# ── Takes ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("opening/grade", {"warmth": 2}),
        ("opening/picture", {"framing": {"portrait": {"zoom": 99}}}),
    ],
)
def test_17_a_value_out_of_range_is_refused_where_it_is_drawn(moments, drawn, name, change):
    before = everything(moments)
    assert refused(patch(moments, name, change), 422)["code"] == "effect_group_value_invalid"
    assert everything(moments) == before


def test_18_19_20_a_new_take_waits_and_keeps_the_place_set_by_hand(moments, drawn):
    world, first = moments, moments.goals["id"]
    ok(
        patch(
            world,
            "goals/picture",
            {"framing": {"portrait": {"zoom": 2, "center_x": 0.3, "center_y": 0.4}}},
        )
    )
    start = values(listing(world), "goals/picture")["start_s"]
    ok(patch(world, "goals/picture", {"start_s": start + 0.2}))
    before, drafts = everything(world), world.drafts()
    second = another_take(world, first)
    assert (everything(world), world.drafts()) == (before, drafts)

    paid = spent(world)
    listed = listing(world)
    states = {t["take_id"]: t["state"] for t in listed["groups"][0]["takes"]}
    assert states == {first: "active", second: "candidate"}
    place = values(listed, "goals/picture")
    listed = ok(decide(world, "goals", second, "accept"))
    states = {t["take_id"]: t["state"] for t in listed["groups"][0]["takes"]}
    assert states == {first: "earlier", second: "active"}
    now = values(listed, "goals/picture")
    assert {k: now[k] for k in ("start_s", "end_s", "framing")} == {
        k: place[k] for k in ("start_s", "end_s", "framing")
    }
    listed = ok(decide(world, "goals", first, "accept"))  # back to the earlier one
    assert (
        everything(world)["media_overlays", part(listed, "goals/picture")["row_id"]]
        == (before["media_overlays", part(listed, "goals/picture")["row_id"]])
    )
    listed = ok(decide(world, "goals", second, "reject"))
    assert [t["state"] for t in listed["groups"][0]["takes"]] == ["active", "rejected"]
    drafts = world.drafts()
    ok(decide(world, "goals", second, "reject"))  # sent again
    ok(decide(world, "goals", first, "accept"))
    assert world.drafts() == drafts
    assert refused(decide(world, "goals", first, "reject"), 409)["code"] == "take_is_active"
    assert spent(world) == paid


def test_19_a_take_accepted_from_an_older_screen_does_not_undo_a_move(moments):
    world, first = moments, moments.goals["id"]
    second = another_take(world, first)
    opened = listing(world)
    ok(patch(world, "goals/picture", {"visible": False}))
    before = everything(world)
    told = refused(decide(world, "goals", second, "accept", opened), 409)
    assert told["code"] == "effect_group_child_changed"
    assert everything(world) == before


def test_19_a_card_outside_a_moment_still_shows_its_new_version(world):
    first = world.make()["active_take_id"]
    second = another_take(world, first)
    assert world.every_cutaway()[0]["active_take_id"] == second


# ── Two writers ─────────────────────────────────────────────────────────────────


def test_21_22_two_changes_from_one_revision(moments):
    world, opened = moments, listing(moments)
    ok(patch(world, "opening/title", {"y_frac": 0.5}, opened))
    ok(patch(world, "opening/subtitle", {"y_frac": 0.7}, opened))
    listed = ok(patch(world, "opening/cue", {"gain": 0.2}, opened))
    assert values(listed, "opening/title")["y_frac"] == 0.5
    assert values(listed, "opening/subtitle")["y_frac"] == 0.7
    before = everything(world)
    told = refused(patch(world, "opening/title", {"color": "#FF0000"}, opened), 409)
    assert told["code"] == "effect_group_child_changed"
    assert everything(world) == before


def test_23_a_change_sent_again_is_written_once(moments):
    world, opened = moments, listing(moments)
    ok(patch(world, "opening/title", {"y_frac": 0.5}, opened))
    drafts = world.drafts()
    ok(patch(world, "opening/title", {"y_frac": 0.5}, opened))
    assert world.drafts() == drafts


def test_21_a_change_made_on_another_video_or_a_lost_revision_is_refused(moments):
    world, opened = moments, listing(moments)
    lost = {**opened, "draft_revision": 9_999}
    told = refused(patch(world, "opening/cue", {"gain": 0.2}, lost), 409)
    assert told["code"] == "effect_group_revision_unknown"
    assert phone.save_edit(world).status_code == 200
    told = refused(patch(world, "opening/cue", {"gain": 0.2}, opened), 409)
    assert told["code"] == "effect_group_video_changed"
    assert values(listing(world), "opening/cue")["gain"] == 0.8


# ── Hidden parts ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["opening/title", "opening/picture", "goals/picture"])
def test_29_a_hidden_part_comes_back_as_it_was_after_a_save(moments, name):
    world, before, paid = moments, everything(moments), spent(moments)
    listed = ok(patch(world, name, {"visible": False}))
    assert part(listed, name)["hidden"]
    assert not any(
        f["edit"] == "local" for k, f in part(listed, name)["fields"].items() if k != "visible"
    )
    row = (part(listed, name)["lane"], part(listed, name)["row_id"])
    assert row not in everything(world)
    assert phone.save_edit(world).status_code == 200
    listed = ok(patch(world, name, {"visible": True}))
    assert not part(listed, name)["hidden"]
    after = everything(world)
    assert after[row] == before[row]
    assert spent(world) == paid


# ── Undo of one moment ──────────────────────────────────────────────────────────


def test_24_undo_of_one_moment_leaves_the_other_and_later_edits(moments):
    world, first, paid = moments, everything(moments), spent(moments)
    ok(patch(world, "opening/title", {"y_frac": 0.6}))
    start = values(listing(world), "goals/picture")["start_s"]
    ok(patch(world, "goals/picture", {"start_s": start + 0.2}))
    lanes = phone.sections(world)
    extra = {**lanes["text_elements"][0], "id": "mine", "text": "Mine", "y_frac": 0.9}
    phone.write(world, text_elements=[*lanes["text_elements"], extra])
    before = everything(world)

    opened = listing(world)
    ok(undo_group(world, "opening", opened))
    after = everything(world)
    assert changed(before, after) == {("text_elements", "title-1")}
    assert after["text_elements", "title-1"] == first["text_elements", "title-1"]
    # The same tap again is refused, not turned into a redo.
    assert refused(undo_group(world, "opening", opened), 409)["code"] == (
        "effect_group_child_changed"
    )
    ok(undo_group(world, "opening"))  # a new tap puts it back
    assert everything(world) == before
    assert spent(world) == paid


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("opening/grade", {"warmth": 0.9}),
        ("opening/title", {"visible": False}),
        ("opening/picture", {"visible": False}),
        ("opening/title", {"texts": {"en": {"text": "Porto"}}}),
    ],
)
def test_24_what_only_the_record_holds_is_undone_too(moments, drawn, name, change):
    world, first = moments, everything(moments)
    ok(patch(world, name, change))
    ok(undo_group(world, "opening"))
    assert everything(world) == first


def test_24_an_accepted_or_rejected_take_is_undone(moments):
    world, first = moments, moments.goals["id"]
    second = another_take(world, first)
    before = everything(world)
    ok(decide(world, "goals", second, "accept"))
    listed = ok(undo_group(world, "goals"))
    assert listed["groups"][0]["active_take_id"] == first
    after = everything(world)
    assert changed(before, after) <= {("record", "goals")}
    ok(undo_group(world, "goals"))
    assert listing(world)["groups"][0]["active_take_id"] == second


def test_24_a_moment_without_an_earlier_change_has_nothing_to_undo(moments):
    world, before = moments, everything(moments)
    assert refused(undo_group(world, "opening"), 409)["code"] == "effect_group_nothing_to_undo"
    ok(patch(world, "goals/picture", {"visible": False}))
    assert refused(undo_group(world, "opening"), 409)["code"] == "effect_group_nothing_to_undo"
    ok(undo_group(world, "goals"))
    assert everything(world) == before


# ── Switches ────────────────────────────────────────────────────────────────────


def test_30_an_old_build_and_a_closed_account_write_nothing(moments, monkeypatch):
    world, opened, drafts = moments, listing(moments), moments.drafts()
    world.features = phone.OLD_BUILD
    assert world.http("GET", url(world)).status_code == 426
    assert patch(world, "opening/cue", {"gain": 0.1}, opened).status_code == 426
    assert undo_group(world, "opening", opened).status_code == 426
    world.features = phone.NEW_BUILD
    monkeypatch.setattr(settings, "effect_groups_enabled", False)
    told = refused(patch(world, "opening/cue", {"gain": 0.1}, opened), 404)
    assert told["code"] == "effect_groups_disabled"
    assert refused(undo_group(world, "opening", opened), 404)["code"] == "effect_groups_disabled"
    assert world.drafts() == drafts


def test_30_another_creators_moment_is_not_found(moments, monkeypatch):
    other = uuid.uuid4()
    monkeypatch.setattr(settings, "effect_groups_user_ids", [str(other)])
    answer = moments.http("GET", url(moments), user_id=other)
    assert refused(answer, 404)["code"] == "not_found"
