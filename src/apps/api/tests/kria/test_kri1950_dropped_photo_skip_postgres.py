"""KRI-1950: "Fotoğraf kullanma" (no photos) is carried out, so Kria never says it was not.

Production thread 04436dfe (Montage, two videos and two photos, a finished video, iPhone 14,
2026-12-28 11:14 UTC, with KRI-1936 live), read with ``scripts/admin.py --prod GET``. The recorded
ask (``only_media_kind: video``) took both photos out of the plan, and the plan still said "I
couldn't tell which clips you asked me to leave out, so I haven't removed any for that."

The clip planner's saved answer is only a fingerprint there. It is the one of an answer with no
clip request left and ``silent_drops == {"exclusion_dropped": 1}``: the planner wrote a skip for
the photos too, and the parser threw it out because it could not check it (words in another
language, or a quote that is not the creator's). KRI-1936 settles a skip that survives the parser;
one the parser threw out was only counted. Which of the shapes below production's was is not
stored, so all of them are played.

The chat, its seams and its helpers are KRI-1936's: real submit -> worker -> planner -> draft on
PostgreSQL, with the clip planner's raw rows read by its real parser.

Ways this goes wrong, written before the fix:
1. The plan leaves the photos out and says it left nothing out (the incident), for every shape of
   thrown-out row, with the link the planner declares and without it.
2. The fix silences a thrown-out skip about something else: the creator's own words for it, a link
   to the wrong ask, another saved ask it may belong to, or a second skip beside the photos.
3. With no recorded "no photos" ask, a thrown-out photo skip is silenced although the photos play.
4. The remake after it, or "with my photos too", loses the photos rule or keeps it too long.
5. A turn that ends on a clip picker keeps its checked list for the tap, and the tap says the
   sentence the first turn did not.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.kria.select_asks import only_video_ask
from app.services.client_protocol import bind_sending_build, unbind_sending_build
from app.tasks.kria_runtime import run_kria_turn
from tests.kria.test_kri945_global_text_journey import (  # noqa: F401
    _dispose_async_engine,  # autouse
    _flags,  # autouse: the production profile
)
from tests.kria.test_kri950_tap_keeps_checked_list_postgres import _submit
from tests.kria.test_kri1936_no_photos_remake_postgres import (
    NO_PHOTOS_ROW,
    PHONE,
    REMAKE,
    _assert_asked_what_to_leave_out,
    _assert_planned_without_photos,
    _chat,
    _extracted,
    _in_edit,
    _live,
    _photos,
    _photos_drawn,
    _rebuild,
    _say,
)

ASK = "Fotoğraf kullanma"
STANDS = {**NO_PHOTOS_ROW, "id": "r4", "description": ASK}
# As production recorded it: the older "use my photos too" ask became this one.
RECORDED = {
    "operation": "change",
    "target_requirement_id": "r2",
    "expected_version": 1,
    **NO_PHOTOS_ROW,
    "description": ASK,
}

# Rows the parser throws out: (attribute, source_quote).
THROWN_OUT = {
    "other-language": ("photos", ASK),
    "other-words": ("fotoğraf kullanımı", ASK),
    "no-words": (None, ASK),
    "quote-not-hers": ("fotoğraf", "Don't use photos"),
    "neither-hers": ("photos", "Don't use photos"),
}


def _row(attribute: str | None, quote: str, link: str | None = None, **more: Any) -> dict[str, Any]:
    return {
        "intent_id": "i1",
        "op": "exclude",
        "attribute": attribute,
        "source_quote": quote,
        "requirement_id": link,
        **more,
    }


def _assert_said_nothing_was_left_out(reply) -> None:  # noqa: ANN001
    assert reply.event_type == "draft_applied", reply.content
    assert "çıkarmamı istediğini anlayamadım" in reply.content, reply.content


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("shape", THROWN_OUT)
async def test_no_photos_is_not_reported_as_not_done(monkeypatch, shape, link) -> None:
    """Failure mode 1."""
    chat = _chat(monkeypatch)
    row = _row(*THROWN_OUT[shape], link)
    _assert_planned_without_photos(chat, await _say(chat, ASK, _extracted(RECORDED), row))


@pytest.mark.asyncio
async def test_the_production_chat(monkeypatch) -> None:
    """Failure modes 1 and 4: the three messages of 11:14, 11:17 and 11:21, and the edit."""
    chat = _chat(monkeypatch)
    thrown_out = _row("photos", ASK, "r2")
    _assert_planned_without_photos(chat, await _say(chat, ASK, _extracted(RECORDED), thrown_out))
    reply = await _say(chat, REMAKE, _extracted(fresh=True), thrown_out)
    _assert_planned_without_photos(chat, reply)
    assert [only_video_ask(req) for req in _live(chat)] == [True], _live(chat)

    photos_too = {
        "operation": "add",
        "kind": "select",
        "scope": "global",
        "description": "fotoğraflarım da olsun",
        "facts": {"include_media_kind": "photo"},
    }
    words = "Baştan yap, fotoğraflarım da olsun"
    reply = await _say(chat, words, _extracted(photos_too, fresh=True))
    assert reply.event_type == "draft_applied", reply.content
    assert _in_edit(chat, chat.strategy) == _photos(chat)
    built = await _rebuild(monkeypatch, chat)
    assert built.photos == _photos_drawn(chat, built) == _photos(chat)


BLURRY = "bulanık çekimi çıkar"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "rows", "saved"),
    [
        # The creator's own words for it, which no saved ask holds.
        (BLURRY, [_row("blurry shot", BLURRY)], []),
        # The same, with the planner's link to the wrong ask.
        (BLURRY, [_row("blurry shot", BLURRY, "r4")], []),
        # Another saved ask: named by the planner, quoted, or only there.
        (BLURRY, [_row("blurry shot", "skip the blurry shot", "r2")], []),
        (f"{ASK}, {BLURRY}", [_row("blurry shot", f"{ASK}, {BLURRY}")], [BLURRY]),
        (BLURRY, [_row("blurry shot", "skip the blurry shot", "r4")], [BLURRY]),
        # Beside the photos: one of the two is something else.
        (
            f"{ASK}, {BLURRY}",
            [
                _row("fotoğraf", ASK, "r4"),
                _row("blurry shot", f"{ASK}, {BLURRY}", "r4", intent_id="i2"),
            ],
            [],
        ),
        (
            f"{ASK}, {BLURRY}",
            [
                _row("photos", ASK, "r4"),
                _row("blurry shot", f"{ASK}, {BLURRY}", "r4", intent_id="i2"),
            ],
            [],
        ),
    ],
    ids=["own-words", "wrong-link", "linked", "quoted", "worded-ask", "beside", "beside-dropped"],
)
async def test_a_thrown_out_skip_for_other_clips_is_still_said(
    monkeypatch, message, rows, saved
) -> None:
    """Failure mode 2."""
    others = [{"id": "r5", "kind": "select", "description": text} for text in saved]
    chat = _chat(monkeypatch, STANDS, *others)
    _assert_said_nothing_was_left_out(await _say(chat, message, _extracted(), *rows))


@pytest.mark.asyncio
async def test_photos_that_play_are_still_said(monkeypatch) -> None:
    """Failure mode 3: only the recorded ask settles it."""
    chat = _chat(monkeypatch)
    reply = await _say(chat, ASK, _extracted(), _row("photos", ASK))
    _assert_said_nothing_was_left_out(reply)
    assert _in_edit(chat, chat.strategy) == _photos(chat)


@pytest.mark.asyncio
async def test_the_tap_after_a_picker_says_nothing_false_either(monkeypatch) -> None:
    """Failure mode 5: the tap reads the checked list back, the thrown-out row with it."""
    blurry = "bulanık çekim"
    worded = {"id": "r5", "kind": "select", "description": f"{blurry} olmasın"}
    chat = _chat(monkeypatch, worded)
    rows = (_row(blurry, f"{blurry} olmasın", "r5"), _row("photos", ASK, "r2", intent_id="i2"))
    asked = await _say(chat, f"{ASK}, {blurry} olmasın", _extracted(RECORDED), *rows)
    _assert_asked_what_to_leave_out(chat, asked, blurry)

    question = asked.payload["clip_question"]
    tapped = question["categories"][0]["candidate_media_ids"][0]
    planned = chat.models.calls["clip_intent_planner"]
    token = bind_sending_build(PHONE)
    try:
        turn = await _submit(
            chat.user_id,
            chat.thread_id,
            message=f"{blurry}: klip 1",
            clip_selection={
                "question_id": question["question_id"],
                "answers": [{"key": question["categories"][0]["key"], "media_ids": [tapped]}],
            },
        )
        await asyncio.to_thread(run_kria_turn.run, turn.turn_id)
    finally:
        unbind_sending_build(token)
    assert chat.models.calls["clip_intent_planner"] == planned, "the list was planned again"
    _assert_planned_without_photos(chat, chat._last_reply())
    assert tapped not in chat.strategy["selected_media_ids"]
