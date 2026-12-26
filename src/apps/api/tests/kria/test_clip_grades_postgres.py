"""The colours of one generated moment, from its record to the recipe the phone renders (KRI-1828).

Through the real draft, Save and recipe compiler with the fake provider. The failure list is in
docs/pipelines/clip-grade.md, and each number is a test below.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.config import settings
from app.kria.recipes import ClipGrade
from app.pipeline.phone_cut_effects import clip_id
from app.services import effect_groups
from app.services.client_protocol import CLIP_GRADE_PROTOCOL
from app.services.effect_group_takes import take_receipt
from tests.kria import cutaway_chain
from tests.kria import effect_group_chain as phone
from tests.kria import test_cut_effects_postgres as cuts
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)

WARM = {"brightness": 0.0, "contrast": 0.1, "saturation": -0.2, "warmth": 0.6}


montage = cuts.world


@pytest.fixture
def world(montage, monkeypatch):  # noqa: ANN001, ANN201
    return draws_grades(montage, monkeypatch)


def draws_grades(edit: Any, monkeypatch: Any) -> Any:
    """`clipGrade` is verified, and the app sends its protocol number as the real one does."""
    verified = sorted({*settings.phone_render_verified_features, "clipGrade"})
    monkeypatch.setattr(settings, "phone_render_verified_features", verified)
    send = edit.http

    def http(method: str, path: str, **options: Any) -> Any:
        named = {"X-Kria-Client-Protocol": str(edit.protocol)}
        return send(method, path, **{**options, "headers": {**named, **options.get("headers", {})}})

    edit.http = http
    return edit


def color(world: Any, group_id: str, grade: dict[str, float] | None) -> None:
    """The draft with this grade on the moment, or without a grade part."""
    groups = phone.sections(world).get(effect_groups.KEY) or []
    for group in groups:
        if group["id"] == group_id:
            group["children"] = [c for c in group["children"] if c["role"] != "grade"]
            if grade is not None:
                group["children"].append({"id": "grade", "role": "grade", "grade": grade})
    phone.write(world, effect_groups=groups)


def graded(made: Any) -> dict[str, dict[str, float]]:
    return {
        clip.id: clip.grade.model_dump()
        for track in made.tracks
        for clip in track.clips
        if clip.grade is not None
    }


def plain(made: Any) -> dict[str, Any]:
    """The recipe without its grades: all that may not change."""
    dumped = made.model_dump(mode="json")
    dumped["required_capabilities"] = sorted({*dumped["required_capabilities"]} - {"clipGrade"})
    for track in dumped["tracks"]:
        for clip in track["clips"]:
            clip.pop("grade", None)
    return dumped


def test_1_2_8_9_only_the_moment_s_clip_is_colored_and_back(world):
    group_id = cuts.playing(world)
    before = cuts.save(world)
    assert "clipGrade" not in before.required_capabilities
    assert '"grade"' not in before.model_dump_json()

    color(world, group_id, WARM)
    # Nothing but the grade changed, and the Save makes the video again.
    colored = cuts.save(world)
    assert graded(colored) == {clip_id(group_id): WARM}
    assert "clipGrade" in colored.required_capabilities
    assert plain(colored) == plain(before)
    # Neutral values are no grade.
    color(world, group_id, dict.fromkeys(WARM, 0.0))
    assert cuts.save(world) == before
    color(world, group_id, WARM)
    assert graded(cuts.save(world)) == {clip_id(group_id): WARM}
    color(world, group_id, None)
    assert cuts.save(world) == before


def test_2_9_a_clip_of_the_main_track_keeps_its_grade_when_it_moves(world):
    rows = cuts.slots(world)
    group = cuts.group_on(rows[1]["slot_id"])
    group["children"].append({"id": "grade", "role": "grade", "grade": WARM})
    phone.write(world, effect_groups=[group])
    assert graded(cuts.save_timeline(world, rows)) == {rows[1]["slot_id"]: WARM}
    # A Save of other lanes, a reorder, and the clip taken out.
    texts = phone.sections(world).get("text_elements") or []
    assert graded(cuts.save(world, text_elements=texts)) == {rows[1]["slot_id"]: WARM}
    first, second, third = cuts.slots(world)
    assert graded(cuts.save_timeline(world, [second, first, third])) == {second["slot_id"]: WARM}
    left = [row for row in cuts.slots(world) if row["slot_id"] != second["slot_id"]]
    assert graded(cuts.save_timeline(world, left)) == {}


def test_7_an_older_app_gets_the_plain_colors_and_keeps_the_grade(world):
    group_id = cuts.playing(world)
    color(world, group_id, WARM)
    assert graded(cuts.save(world)) == {clip_id(group_id): WARM}
    path = f"/me/jobs/{world.edit.job_id}/device-render?variant_id={cuts.montage.VARIANT}"

    world.protocol = CLIP_GRADE_PROTOCOL - 1
    told = world.http("GET", path)
    assert '"feature":"clip_grade"' in told.text.replace(" ", ""), told.text
    assert graded(cuts.save(world)) == {}
    [group] = cuts.stored(world).values()
    assert group["children"][-1]["grade"] == WARM
    # Nothing but the app changed.
    world.protocol = CLIP_GRADE_PROTOCOL
    assert graded(cuts.save(world)) == {clip_id(group_id): WARM}


@pytest.mark.parametrize("off", ["verified", "groups"])
def test_10_switched_off_the_video_saves_in_its_own_colors(world, monkeypatch, off):
    group_id = cuts.playing(world)
    color(world, group_id, WARM)
    cuts.save(world)
    if off == "groups":
        monkeypatch.setattr(settings, "effect_groups_enabled", False)
    else:
        verified = [f for f in settings.phone_render_verified_features if f != "clipGrade"]
        monkeypatch.setattr(settings, "phone_render_verified_features", verified)
    texts = phone.sections(world).get("text_elements") or []
    assert graded(cuts.save(world, text_elements=texts)) == {}
    assert cuts.stored(world)[group_id]["children"][-1]["grade"] == WARM


def test_2_8_a_card_over_speech_is_colored_in_a_talking_edit(monkeypatch):
    talking = draws_grades(cutaway_chain.start(monkeypatch), monkeypatch)
    try:
        phone.allow_editing(monkeypatch)
        phone.stock_photo(talking)
        phone.bucket(monkeypatch)
        phone.read(talking)
        phone.switch_on(talking, monkeypatch)
        talking.make()
        phone.posters(talking)
        [card], [operation] = talking.cards(), talking.operations()
        receipt = take_receipt(operation)
        group = {
            **{"id": "goals", "version": 1, "kind": "speech_overlay"},
            "placement": {"type": "cover"},
            "children": [
                {
                    "id": "picture",
                    "role": "picture",
                    "ref": {"lane": "media_overlays", "row_id": card["id"]},
                }
            ],
            **{"active_take_id": receipt["id"], "takes": [receipt]},
        }

        def saved(*, grade: dict[str, float]) -> Any:
            part = {"id": "grade", "role": "grade", "grade": grade}
            phone.write(talking, effect_groups=[{**group, "children": [*group["children"], part]}])
            answer = phone.save_edit(
                talking, effect_groups=phone.sections(talking)[effect_groups.KEY]
            )
            assert answer.status_code == 200, answer.text
            return recipe_of(talking)

        before = saved(grade={})
        assert graded(before) == {}
        colored = saved(grade=WARM)
        assert graded(colored) == {f"subtitled-overlay-{card['id']}": WARM}
        assert plain(colored) == plain(before)
        assert saved(grade={}) == before
    finally:
        cutaway_chain.finish(talking)


def recipe_of(edit: Any) -> Any:
    from app.database import sync_session
    from app.models import Job
    from app.services.device_render import device_status

    with sync_session() as db:
        return device_status(db.get(Job, edit.edit.job_id), "subtitled").request.recipe


@pytest.mark.parametrize("bad", [{}, {"brightness": 1.01}, {"warmth": -2}, {"hue": 0.1}])
def test_3_a_value_the_phone_would_refuse_never_reaches_it(bad):
    with pytest.raises(ValidationError):
        ClipGrade(**bad)
