"""A chat reply never shows a raw upload name: the live phone run said "Open with
A4C1A251-2352-44C3-B9C7-8CB4BF2F21CA-02_rashford_2636_9×16.mp4; it gives the story an immediate
visual point of view." (`project.inspect`, Talking project).

The iOS app stages every pick as "<36-char upload UUID>-<name Photos gives>" and shows the creator
the name WITHOUT that prefix. `_snapshot` copied the staged name into `media_labels`, and
`_inspect_project` printed `media_labels[0]`. Ways this can fail, each pinned below:

 1. The staged name (UUID prefix, extension) reaches the reply: the live bug.
 2. It reaches `available_media` (the tool result the app also reads) or the snapshot itself.
 3. A name that is ONLY an id once the prefix is gone (Photos names some assets by UUID) is still
    an id on screen: it must read "Clip N".
 4. A clip with no file name falls back to its media id ("asset-...", a UUID) instead of "Clip N".
 5. `strongest_moment` carries a staged name or id and is printed as written.
 6. A snapshot built elsewhere (replay fixtures, `kria_dev`) holds raw labels: the registry is the
    last fence, so it cleans them too.
 7. Over-stripping: a real name ("IMG_7382", "02_rashford_2636_9×16", an upper-case ".MOV", a lower-
    case prefix) is mangled, or a dot in a non-media name ("v1.2 final") is eaten.
 8. The Turkish sentence shows the raw name (the two languages share one label).
 9. Free text (a stored strongest moment, a replay label) is cut like a file path: "before/after"
    loses its first half.
10. Sibling site: the background pool the planner is shown (`_background_pool_rows`) labels a
    photo by its staged name too.
11. Sibling site: the opener chip ("Start with {filename}", `suggestion_chips._clip_rows`) names a
    clip whose only name is an id.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from app.kria.contracts import KriaTurnPlan
from app.kria.registry import KRIA_TOOLS
from app.kria.replay import KriaReplayFixture, replay_fixture
from app.kria.reply_language import reply_language_for
from app.tasks.kria_runtime import _snapshot

UPLOAD_ID = "A4C1A251-2352-44C3-B9C7-8CB4BF2F21CA"
LIVE_NAME = f"{UPLOAD_ID}-02_rashford_2636_9×16.mp4"
HUMAN = "02_rashford_2636_9×16"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _thread(*media: dict, **state: object) -> SimpleNamespace:
    return SimpleNamespace(
        id="thread-1",
        creator_id="creator-1",
        active_plan_item_id=None,
        state={"media": list(media), **state},
    )


def _inspect(snapshot: dict) -> dict:
    inspect = KRIA_TOOLS.get("project.inspect", 1)
    return inspect.handler(inspect.arguments_model(), snapshot).model_dump(mode="json")


def _reply(*media: dict, **state: object) -> dict:
    return _inspect(_snapshot(_thread(*media, **state)))


def _no_raw_name(text: str) -> None:
    assert not _UUID.search(text), text
    assert ".mp4" not in text.lower() and ".mov" not in text.lower(), text


def test_live_run_reply_names_the_clip_as_the_app_shows_it() -> None:
    result = _reply({"media_id": "media-1", "filename": LIVE_NAME})

    assert result["editorial_decision"] == (
        f"Open with “{HUMAN}”; it gives the story an immediate visual point of view."
    )
    _no_raw_name(result["editorial_decision"])


def test_snapshot_and_tool_result_carry_the_human_name() -> None:
    thread = _thread(
        {"media_id": "m1", "filename": LIVE_NAME},
        {"media_id": "m2", "filename": f"{UPLOAD_ID.lower()}-IMG_7382.MOV"},
    )
    snapshot = _snapshot(thread)

    assert snapshot["media_labels"] == [HUMAN, "IMG_7382"]
    assert _inspect(snapshot)["available_media"] == [HUMAN, "IMG_7382"]


@pytest.mark.parametrize(
    "media",
    [
        # Photos named the asset by UUID: the name is an id even after the staging prefix goes.
        {"media_id": "m1", "filename": f"{UPLOAD_ID}-B964DD9A-A978-4DAD-BAE2-8E79B293AE12.mp4"},
        {"media_id": "m1", "filename": f"{UPLOAD_ID}-"},
        {"media_id": "m1", "filename": ""},
        # No file name at all: the media id (a UUID, or a legacy "asset-..." id) is no name.
        {"media_id": f"asset-{UPLOAD_ID}"},
        {"media_id": UPLOAD_ID},
    ],
)
def test_a_name_that_is_only_an_id_reads_as_clip_n(media: dict) -> None:
    result = _reply(media)

    assert result["available_media"] == ["Clip 1"]
    assert result["editorial_decision"].startswith("Open with clip 1;")
    _no_raw_name(result["editorial_decision"])


def test_turkish_reply_for_an_unnamed_clip_is_turkish() -> None:
    with reply_language_for("tr"):
        result = _reply({"media_id": "m1", "filename": UPLOAD_ID})

    assert result["editorial_decision"].startswith("1. klip ile aç;")


def test_clip_n_is_the_clips_place_not_always_one() -> None:
    result = _reply(
        {"media_id": "m1", "filename": "IMG_7382.MOV"},
        {"media_id": "m2"},
    )

    assert result["available_media"] == ["IMG_7382", "Clip 2"]


def test_a_staged_strongest_moment_is_never_printed() -> None:
    clip = {"media_id": "m1", "filename": "IMG_7382.MOV"}
    # An id is no name: the first clip's own name stands in for it.
    for raw in (UPLOAD_ID, f"asset-{UPLOAD_ID}"):
        result = _reply(clip, strongest_moment=raw)
        assert result["editorial_decision"].startswith("Open with “IMG_7382”;")
    # A staged name is shown as the app shows it.
    staged = _reply(clip, strongest_moment=LIVE_NAME)
    assert staged["editorial_decision"].startswith(f"Open with “{HUMAN}”;")
    _no_raw_name(staged["editorial_decision"])
    # A moment the thread stored in the creator's words is kept.
    kept = _reply(clip, strongest_moment="the pour")
    assert kept["editorial_decision"].startswith("Open with “the pour”;")


def test_registry_cleans_labels_a_replay_snapshot_carries_raw() -> None:
    result = _inspect({"media_labels": [LIVE_NAME, f"asset-{UPLOAD_ID}"], "edit_format": "talking"})

    assert result["available_media"] == [HUMAN, "Clip 2"]
    _no_raw_name(result["editorial_decision"])


def test_replay_turn_through_the_whole_registry_path() -> None:
    fixture = KriaReplayFixture(
        fixture_id="kri-media-label-upload-names",
        user_message="Suggest an edit.",
        snapshot={"media_labels": [LIVE_NAME], "edit_format": "talking"},
        plan=KriaTurnPlan.model_validate(
            {
                "schema_version": 2,
                "mode": "act",
                "turn_value": "decision",
                "evidence_ids": ["trusted-project-snapshot"],
                "intents": [
                    {
                        "intent_id": "inspect-project",
                        "tool_name": "project.inspect",
                        "tool_version": 1,
                        "arguments": {},
                        "depends_on": [],
                    }
                ],
            }
        ),
    )

    trace = replay_fixture(fixture)

    assert trace.response.message == (
        f"Open with “{HUMAN}”; it gives the story an immediate visual point of view."
    )
    _no_raw_name(trace.response.message)


def test_turkish_reply_shows_the_same_human_name() -> None:
    with reply_language_for("tr"):
        result = _reply({"media_id": "m1", "filename": LIVE_NAME})

    assert result["editorial_decision"].startswith(f"“{HUMAN}” ile aç;")
    _no_raw_name(result["editorial_decision"])


@pytest.mark.parametrize(
    ("raw", "label"),
    [
        ("IMG_7382.MOV", "IMG_7382"),
        ("v1.2 final.mp4", "v1.2 final"),
        ("beach", "beach"),
        (f"{UPLOAD_ID.lower()}-M1_08_footage.mp4", "M1_08_footage"),
    ],
)
def test_real_names_survive(raw: str, label: str) -> None:
    assert _reply({"media_id": "m1", "filename": raw})["available_media"] == [label]


class _Pool:
    """A db whose one query returns the given pool rows (the query shape is not under test)."""

    def __init__(self, *rows: SimpleNamespace) -> None:
        self._rows = rows

    def begin_nested(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def savepoint():
            yield

        return savepoint()

    async def execute(self, _statement):
        rows = self._rows
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: list(rows)))


@pytest.mark.asyncio
async def test_background_pool_the_planner_sees_labels_a_photo_by_its_app_name() -> None:
    from app.kria.planner import _background_pool_rows

    def photo(name: str | None) -> SimpleNamespace:
        return SimpleNamespace(
            id=name or "none", kind="image", source_filename=name, duration_s=None, user_context=""
        )

    rows = await _background_pool_rows(
        _Pool(photo(f"{UPLOAD_ID}-IMG_7382.HEIC"), photo(f"{UPLOAD_ID}-"), photo(None)),
        SimpleNamespace(id="item-1", content_plan_id="plan-1"),
    )

    assert rows[0]["label"] == "IMG_7382"
    # Nothing readable: no label at all, never the staged name or an id.
    assert "label" not in rows[1] and "label" not in rows[2]


def test_words_that_are_not_file_names_are_kept_as_written() -> None:
    """A snapshot label or a stored strongest moment is often words, not a file name: a slash is
    not a path, and "Q3.m" is not an extension (failure mode 10: free text cut like a basename)."""
    result = _inspect(
        {
            "media_labels": ["before/after shot", "whisking close-up", "Q3.m"],
            "strongest_moment": "the before/after shot",
        }
    )

    assert result["available_media"] == ["before/after shot", "whisking close-up", "Q3.m"]
    assert result["editorial_decision"].startswith("Open with “the before/after shot”;")


def test_opener_chip_never_names_a_clip_by_an_id() -> None:
    """Sibling site: "Start with {filename}" (`suggestion_chips._clip_rows`). A clip whose only
    name is an id has no creator-owned name to refer to it by, so the chip skips it."""
    from app.services.suggestion_chips import _clip_rows

    item = SimpleNamespace(
        clip_assignments=[
            {"media_id": "m1", "source_filename": f"{UPLOAD_ID}-IMG_7382.MOV"},
            {"media_id": "m2", "source_filename": f"{UPLOAD_ID}-{UPLOAD_ID.lower()}.mp4"},
        ]
    )

    assert [row["filename"] for row in _clip_rows(item)] == ["IMG_7382", ""]
