"""The iPhone's own requests keep a generated moment (KRI-1817), on real Postgres.

``effect_group_requests.json`` holds a saved edit as the editor opens it, and the bodies the app
sends from it. ``EffectGroupKeepingTests.swift`` builds each body in the app and compares it with
the file. These tests check that the server still opens that edit, and post the same bodies to the
real routes. The P numbers are those of "On the iPhone" in docs/pipelines/video-groups.md.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tests.kria import effect_group_chain as phone
from tests.kria.test_effect_groups_postgres import (  # noqa: F401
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

WIRE = Path(__file__).resolve().parents[4] / "apps/ios/Tests/Fixtures/effect_group_requests.json"
LANES = (*phone.EDIT_LANES, "effect_groups")


class Names:
    """This run's ids, hashes and times against the numbered ones of the file."""

    def __init__(self) -> None:
        self.seen: dict[str, str] = {}

    def hide(self, value):  # noqa: ANN001, ANN201
        text = json.dumps(value, sort_keys=True)
        for real, name in self.seen.items():
            text = text.replace(real, name)
        text = phone._VOLATILE.sub(
            lambda match: self.seen.setdefault(match.group(0), f"@{len(self.seen) - 1}@"), text
        )
        return json.loads(text)

    def fill(self, value):  # noqa: ANN001, ANN201
        text = json.dumps(value)
        for real, name in self.seen.items():
            text = text.replace(name, real)
        return json.loads(text)


@pytest.fixture
def opened(moments):  # noqa: ANN001, ANN201, F811
    """Both moments saved, and the edit the editor then opens."""
    saved = phone.save_edit(moments, effect_groups=phone.sections(moments)["effect_groups"])
    assert saved.status_code == 200, saved.text
    video = phone.variant(moments)
    names = Names()
    names.seen[video["sound_effects"][0]["sound_effect_id"]] = "@sound@"
    moments.names = names
    moments.opened = names.hide({lane: video[lane] for lane in LANES})
    return moments


def pinned() -> dict:
    return json.loads(WIRE.read_text())


def send(world, name: str, **changes):  # noqa: ANN001, ANN003, ANN201, F811
    """The app's body, with this run's ids and the versions of the video and the draft open now."""
    body = world.names.fill(pinned()["saves"][name])
    body.pop("base_generation")
    body["chat_draft_revision"] = phone.read(world)["draft_revision"]
    return phone.save(world, **{**body, **changes})


def reworded(before: dict) -> dict:
    """The moments after "title_changed": the record follows the row, and nothing else moves."""
    after = copy.deepcopy(before)
    title = next(child for child in after["opening"]["children"] if child["id"] == "title")
    title["texts"]["tr"]["text"] = "Lizbon'da"
    return after


def test_the_file_is_the_edit_the_server_opens(opened):
    assert opened.opened == pinned()["opened"]


def test_p1_a_changed_title_keeps_both_moments_whole(opened):
    before, paid = groups(opened), spent(opened)
    answer = send(opened, "title_changed")
    assert answer.status_code == 200, answer.text
    assert groups(opened) == reworded(before)
    assert rows(opened, before["opening"])["title"]["text"] == "Lizbon'da"
    assert spent(opened) == paid


def test_p1_a_save_without_the_layer_drops_that_moment_only(opened):
    before, paid = groups(opened), spent(opened)
    answer = send(opened, "layer_deleted")
    assert answer.status_code == 200, answer.text
    assert groups(opened) == {"opening": before["opening"]}
    assert spent(opened) == paid


def test_p2_a_body_that_says_nothing_leaves_the_moments_alone_and_null_clears_them(opened):
    before = groups(opened)
    assert "effect_groups" not in pinned()["saves"]["no_moments"]
    assert send(opened, "no_moments").status_code == 200
    assert groups(opened) == reworded(before)
    assert send(opened, "no_moments", effect_groups=None).status_code == 200
    assert groups(opened) == {}


def test_p3_a_record_of_a_later_version_is_stored_as_it_came(opened):
    sent = opened.names.fill(pinned()["saves"]["later_version"])["effect_groups"]
    opened.set_variant(effect_groups=sent, render_generation_id="later")
    answer = send(opened, "later_version")
    assert answer.status_code == 200, answer.text
    assert groups(opened)["goals"] == sent[0]


def test_p10_the_three_refusals_the_app_words(opened):
    good = opened.names.fill(pinned()["saves"]["title_changed"])["effect_groups"]
    before = groups(opened)
    foreign, broken = copy.deepcopy(good), copy.deepcopy(good)
    broken[0]["children"] = "none"
    foreign[0]["sources"][0]["media_id"] = "someone-elses-clip"
    for code, sent in {
        "effect_group_invalid": broken,
        "effect_group_foreign_media": foreign,
    }.items():
        answer = send(opened, "title_changed", effect_groups=sent)
        assert (answer.status_code, answer.json()["detail"]["code"]) == (422, code)
    later = [{"id": "goals", "version": 99, "layers": 1}, good[1]]
    opened.set_variant(effect_groups=later, render_generation_id="later")
    unknown = [{**later[0], "layers": 2}, good[1]]
    answer = send(opened, "title_changed", effect_groups=unknown)
    assert (answer.status_code, answer.json()["detail"]["code"]) == (422, "effect_group_version")
    opened.set_variant(effect_groups=good, render_generation_id="again")
    assert groups(opened) == before


def test_a_build_without_the_token_is_not_heard(opened):
    before = groups(opened)
    opened.features = phone.OLD_BUILD
    assert send(opened, "title_changed", effect_groups=[]).status_code == 200
    assert groups(opened) == reworded(before)
