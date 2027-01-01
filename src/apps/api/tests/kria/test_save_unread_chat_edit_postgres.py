"""A Save never leaves out a chat edit the phone had not read (KRI-1932), on real Postgres through
the phone's own requests.

The chat places a clip in the draft and says "Added". The Editor learns of it from a read of its
own. A Save sent before that read replaced the video the draft was built on, so the draft became
history: the clip was in no video, and no later read brought it back. The Save now names the
newest chat draft the Editor has read (``chat_draft_revision``) and is refused, with nothing
stored, while a newer one waits.

Failure list, written before the code:

1. The Editor read the draft, then the chat placed a clip: the Save would leave the clip out.
2. The Editor has read no chat draft at all (every read failed): the same loss.
3. The chat took an edit back ("undo that") and the Editor still shows it: the Save would put it in.
4. A refused Save stores something, or moves the chat's draft: the next try starts from less.
5. After the read the Save goes through, with the clip once and the creator's own edit. The clip
   is the card the chat placed, same id and time: in the saved video, when the project is opened
   again and in the exported video.
6. The creator took the clip out after reading it: that is their edit, and it is saved.
7. A project whose chat changed nothing, or whose draft belongs to an earlier video, is refused:
   nobody could save.
8. A build from before this change names no draft: it saves as it did.
9. The clip is being placed at that very moment, its draft not committed yet: the Save sees no
   newer draft and goes through, and the clip stays behind on the video before it.
10. The other way round: the Save is being stored while the clip is placed, on the video that is
    about to be replaced.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import text

from app.database import sync_session
from tests.fixtures.fake_fal import fake_clip
from tests.kria import cutaway_chain
from tests.kria import effect_group_chain as phone
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)  # a clip is ordered, made and placed for each project

OLD = "a build that names no draft"
SEEDED = {"card-fullscreen", "card-pip"}
TITLE = {
    "id": "own-title",
    "text": "My own title",
    "start_s": 0.0,
    "end_s": 2.0,
    "role": "generative_intro",
    "font_family": "Playfair Display",
    "size_px": 72,
    "color": "#FFFFFF",
    "effect": "static",
    "alignment": "center",
    "position": "middle",
}


@pytest.fixture(scope="module")
def clip() -> bytes:
    return fake_clip(duration_s=3)


@pytest.fixture
def world(monkeypatch, clip):  # noqa: ANN001, ANN201
    built = cutaway_chain.start(monkeypatch, clip)
    phone.allow_editing(monkeypatch)
    phone.stock_photo(built)
    built.store = phone.bucket(monkeypatch)
    yield built
    cutaway_chain.finish(built)


def _save(world, seen, **lanes):  # noqa: ANN001, ANN003, ANN202
    """The phone's Save of the creator's own title, naming the newest chat draft it has read."""
    named = {} if seen == OLD else {"chat_draft_revision": seen}
    return phone.save(
        world, **{"editor_state_version": 2, "text_elements": [TITLE], **named, **lanes}
    )


def _save_with(world, draft: dict[str, Any]) -> Any:  # noqa: ANN001
    """The Save after the phone has read ``draft``: the chat's cards and the creator's title."""
    cards = draft["snapshot"]["editor_payload"]["media_overlays"]
    return _save(world, draft["draft_revision"], media_overlays=cards)


def _clip(world) -> str:  # noqa: ANN001
    """The chat places a finished clip in the draft; the id of its card."""
    card = world.make()
    phone.posters(world)
    return card["card_id"]


def _video(world) -> tuple[list[str], list[str]]:  # noqa: ANN001
    """What the saved video shows: the cards added to the seeded edit's own two, and its texts."""
    saved = phone.variant(world)
    return (
        [row["id"] for row in saved.get("media_overlays") or [] if row["id"] not in SEEDED],
        [row["text"] for row in saved.get("text_elements") or []],
    )


def _exported(world, card: str) -> list[tuple[float, float]]:  # noqa: ANN001
    """When the card plays in the video the phone is told to make: one window for each time."""
    from app.services.device_render import device_status  # noqa: PLC0415
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job  # noqa: PLC0415

    recipe = device_status(load_job(world.edit), phone.VARIANT).request.recipe
    return [
        (row.timeline_start, pytest.approx(row.timeline_start + row.source_duration))
        for track in recipe.tracks
        for row in getattr(track, "clips", [])
        if row.id.endswith(card)
    ]


def _assert_refused(world, seen) -> None:  # noqa: ANN001
    before, draft = phone.variant(world), phone.read(world)
    answer = _save(world, seen)
    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"] == {"code": "chat_edit_unread"}
    assert answer.json()["problem"]["code"] == "chat_edit_unread"
    assert answer.json()["problem"]["recovery"] == "none", "the video itself is no newer"
    assert phone.variant(world) == before, "nothing of the Save is stored"
    assert phone.read(world) == draft, "the chat's draft is still the video's"
    assert draft["head_current"] is True


@pytest.mark.parametrize("reads", ["opened before the clip", "never read"])
def test_1_2_4_5_a_clip_the_editor_has_not_read_is_never_left_out(world, reads):  # noqa: ANN001
    seen = phone.read(world)["draft_revision"] if reads == "opened before the clip" else None
    card = _clip(world)

    _assert_refused(world, seen)

    draft = phone.read(world)
    cards = draft["snapshot"]["editor_payload"]["media_overlays"]
    assert {row["id"] for row in cards} == SEEDED | {card}
    answer = _save(world, draft["draft_revision"], media_overlays=cards)
    assert answer.status_code == 200, answer.text
    assert _video(world) == ([card], [TITLE["text"]]), "the clip once, and her title"
    placed = next(row for row in cards if row["id"] == card)
    (reopened,) = [r for r in phone.sections(world)["media_overlays"] if r["id"] == card]
    assert placed.items() <= reopened.items(), "opened again: the same card, once"
    assert _exported(world, card) == [(placed["start_s"], placed["end_s"])], "exported: once, there"


def test_3_an_edit_the_chat_took_back_is_not_saved_unread(world):  # noqa: ANN001
    phone.read(world)
    _clip(world)
    seen = phone.read(world)["draft_revision"]
    assert phone.undo(world).status_code == 200

    _assert_refused(world, seen)

    assert _save(world, phone.read(world)["draft_revision"]).status_code == 200
    assert _video(world) == ([], [TITLE["text"]])


def test_6_a_clip_the_creator_took_out_stays_out(world):  # noqa: ANN001
    card, draft = _clip(world), phone.read(world)
    cards = draft["snapshot"]["editor_payload"]["media_overlays"]
    kept = [row for row in cards if row["id"] != card]
    answer = _save(world, draft["draft_revision"], media_overlays=kept)
    assert answer.status_code == 200, answer.text
    assert _video(world) == ([], [TITLE["text"]])


def test_7_a_chat_that_changed_nothing_refuses_no_save(world):  # noqa: ANN001
    assert _save(world, None).status_code == 200, "the draft was never opened"
    phone.read(world)
    assert _save(world, None).status_code == 200, "opened, and the phone could not read it"


def test_7_a_draft_of_an_earlier_video_refuses_no_save(world):  # noqa: ANN001
    seen = phone.read(world)["draft_revision"]
    _clip(world)
    assert _save(world, OLD, editor_state_version=None).status_code == 200
    assert phone.read(world)["head_current"] is False
    for named in (seen, None):
        assert _save(world, named, editor_state_version=None).status_code == 200


def test_7_the_draft_a_save_writes_itself_refuses_no_save(world):  # noqa: ANN001
    _clip(world)
    saved = _save(world, phone.read(world)["draft_revision"])
    assert saved.status_code == 200, saved.text
    own = saved.json()["draft"]["draft_revision"]
    assert _save(world, own, text_elements=[]).status_code == 200


def test_8_a_build_from_before_saves_as_it_did(world):  # noqa: ANN001
    card = _clip(world)
    assert _save(world, OLD).status_code == 200
    assert _video(world) == ([], [TITLE["text"]]), "the loss this change is about"
    assert _exported(world, card) == []


def _waits_for_a_lock() -> bool:
    with sync_session() as db:
        return bool(
            db.scalar(
                text(
                    "select count(*) from pg_stat_activity"
                    " where datname = current_database() and cardinality(pg_blocking_pids(pid)) > 0"
                )
            )
        )


class _Meanwhile:
    """Runs ``work`` in a thread, and comes back once Postgres makes it wait for the caller."""

    def __init__(self, work: Callable[[], Any]) -> None:
        self.work, self.answer, self.error = work, None, None
        self.thread: threading.Thread | None = None
        self.waited = False

    def _run(self) -> None:
        try:
            self.answer = self.work()
        except BaseException as exc:  # noqa: BLE001 - told to the test in `result`
            self.error = exc

    def start(self) -> None:
        if self.thread is not None:
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and self.thread.is_alive() and not self.waited:
            self.waited = _waits_for_a_lock()
            time.sleep(0.02)

    def result(self) -> Any:
        assert self.thread is not None, "never started"
        self.thread.join(60)
        assert not self.thread.is_alive(), "still waiting for a lock"
        if self.error is not None:
            raise self.error
        return self.answer


def test_9_a_save_waits_for_a_clip_that_is_being_placed(world, monkeypatch):  # noqa: ANN001
    from app.services import scene_placement  # noqa: PLC0415

    seen, before = phone.read(world)["draft_revision"], phone.variant(world)
    save = _Meanwhile(lambda: _save(world, seen))
    write = scene_placement._write

    def placed_but_not_committed(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        write(*args, **kwargs)
        save.start()

    monkeypatch.setattr(scene_placement, "_write", placed_but_not_committed)
    card = _clip(world)
    assert save.waited, "the Save was not there while the clip was being placed"
    answer = save.result()
    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"] == {"code": "chat_edit_unread"}
    assert phone.variant(world) == before, "nothing of the Save is stored"

    assert _save_with(world, phone.read(world)).status_code == 200
    assert _video(world) == ([card], [TITLE["text"]])


def test_10_a_clip_placed_during_a_save_lands_on_the_new_video(world, monkeypatch):  # noqa: ANN001
    from app.routes import plan_items  # noqa: PLC0415

    seen = phone.read(world)["draft_revision"]
    cutaway = world.tap(world.quote())["cutaway_id"]
    world.work()
    assert world.cards() == [], "the clip is made and not placed yet"
    place = _Meanwhile(lambda: world.ok(f"/{cutaway}/poll"))
    refuse = plan_items._refuse_unread_chat_edit

    async def checked_but_not_stored(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        await refuse(*args, **kwargs)
        place.start()

    monkeypatch.setattr(plan_items, "_refuse_unread_chat_edit", checked_but_not_stored)
    answer = _save(world, seen)
    assert answer.status_code == 200, answer.text
    assert place.waited, "the clip was not being placed while the Save was stored"
    card = place.result()["card_id"]
    phone.posters(world)
    draft = phone.read(world)
    assert draft["head_current"] is True, "the clip's draft is of the new video"
    assert card in [row["id"] for row in draft["snapshot"]["editor_payload"]["media_overlays"]]

    assert _save_with(world, draft).status_code == 200
    assert _video(world) == ([card], [TITLE["text"]])
