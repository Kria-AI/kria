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
Found by an independent review of the first version, written before their fix:
6. The ask is saved in other words than were typed (a full stop, a longer or shorter sentence, a
   paraphrase, a curly apostrophe, letters typed without their dots), so the row no longer matches
   it and the sentence is back, in this turn or after the remake.
7. The row quotes a whole message that holds another skip too, saved in other words, and that skip
   goes silent.
8. The planner writes the one ask twice, one of the two thrown out, and the sentence is back.
9. After "with my photos too" the planner reads the old message again, and Kria says that it could
   not tell which clips to leave out.
Found by its second look, written before their fix:
10. The message holds a second skip that was never saved, and a line break or a dash is all that
    parts the two (a line break is a space by the time it is read): that skip goes silent.
11. The ask is saved by changing an older one, or is changed later, so its first words are gone
    from the newest version and the sentence is back.
12. The newest message is "no photos", the thrown-out row is about an older skip that still stands.
13. "No photos" was taken back and is said again, but not saved this time: the photos play.
14. A row about "the videos" is taken for the photos, because the ask reads "only the videos".
Asked in review of the PR (Tadic, #prs, 2026-12-29), written before their fix:
15. One saved ask holds two skips ("Don't use photos, and leave out the stadium video") and the
    planner's one row is the stadium video: it goes silent, because it is tied to that ask by its
    words, its id, or by being the only row. Whether the parser threw it out, or kept it and it
    matched no clip. Also with nothing but a verb between the two, and after the remake.
16. The ask is saved as the photos alone, the message held the stadium video too, and the row is
    only tied to the ask by its id, or quotes the wrong half of the message.
17. The fix for 15 brings the sentence back when both halves are about the photos ("Fotoğraf
    kullanma, sadece videolar olsun").
18. The fix knows the photo words of some languages only: "Keine Bilder verwenden" is asked about.
    Changed by 19: Kria may ask or say so there, unless the row itself says the photos.
Asked in the second review of the PR (Tadic, #prs, 2026-12-29), written before their fix:
19. One ask holds two skips in a language the code cannot read, with nothing it knows between them
    ("Keine Bilder kein Stadionvideo"), and the row is the other one: it stands in the ask, no photo
    word is known there, so it is taken for the photos and goes silent. Prefer to say it.
20. The same where the photo word is known and the verb is not ("No photos no stadium video"): a
    row that names nothing and quotes it all, or names a clip *with* a photo, goes silent.
21. The same behind one verb the code knows ("Don't use photos stadium video").
22. "No photos" was never saved, and a later turn's row quotes that older message: the photos play.
23. The fix for 19 to 21 asks about the photos again when the planner copies the creator's words
    for them ("any photos").
24. The row's label is "videos" and it quotes the photo half: it is not about the photos.
25. "No photos" was saved in other words, in a message with another wish, and taken back: the row
    that quotes that message says that Kria could not tell.
Found by rereading the fix for 19 to 25, written before their fix:
26. The other clip only starts like a photo word: the photographer ("fotoğrafçı"), a photobooth.
27. One verb leaves out a list with no mark in it (a line break is a space by the time it is read),
    the photos last or a clip with a photo in it: the row about the other one goes silent.
28. A mark, a joining word or a second verb parts the ask in two, and the row that says "photos"
    quotes the other half, which another saved ask holds too: it goes silent.
29. The brief read a skip of something else as "no photos" ("Fotoğraf duvarını kullanma", the photo
    wall): the photos are out, that clip is not, and nobody says so.
30. The message holds another wish, so only the saved ask is the photos alone, and the planner's
    "any photos" is asked about.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

from app.kria.select_asks import only_video_ask
from app.services.client_protocol import bind_sending_build, unbind_sending_build
from app.tasks.kria_runtime import run_kria_turn
from tests.kria import test_kri1936_no_photos_remake_postgres as kri1936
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
STANDS = {
    **NO_PHOTOS_ROW,
    "id": "r4",
    "description": ASK,
    "source_turn_id": "7f0c6a54-7f3c-4c0e-9a55-1d2f6f0b1950",
}
# As production recorded it: the older "use my photos too" ask became this one.
RECORDED = {
    "operation": "change",
    "target_requirement_id": "r2",
    "expected_version": 1,
    **NO_PHOTOS_ROW,
    "description": ASK,
}

PHOTOS_TOO = "Baştan yap, fotoğraflarım da olsun"
PHOTOS_TOO_ASK = {
    "operation": "add",
    "kind": "select",
    "scope": "global",
    "description": "fotoğraflarım da olsun",
    "facts": {"include_media_kind": "photo"},
}

# Rows the parser throws out: (attribute, source_quote).
THROWN_OUT = {
    "other-language": ("photos", ASK),
    "other-words": ("fotoğraf kullanımı", ASK),
    "no-words": (None, ASK),
    "quote-not-theirs": ("fotoğraf", "Don't use photos"),
    "neither-theirs": ("photos", "Don't use photos"),
}


@pytest.fixture(autouse=True)
def _saved_in_earlier_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    """As in production: every saved ask names the turn that recorded it."""
    turn = str(uuid.uuid4())
    saved = [{**row, "source_turn_id": turn} for row in kri1936.SAVED]
    monkeypatch.setattr(kri1936, "SAVED", saved)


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
    """No "no photos" stands, so the photos play and this is true."""
    assert reply.event_type == "draft_applied", reply.content
    assert "çıkarmamı istediğini anlayamadım" in reply.content, reply.content


def _assert_named(chat, reply, *, has_name: bool = True) -> None:  # noqa: ANN001
    """The photos are out, and Kria names the other skip in the words of its row (the last one).

    ``has_name=False``: the row says only "photo" and a quote the creator never wrote.
    """
    assert reply.event_type == "draft_applied", reply.content
    assert "çıkarmamı istediğini anlayamadım" not in reply.content, reply.content
    assert not _in_edit(chat, chat.strategy)
    if not has_name:
        assert "Bütün fotoğrafları çıkardım. Başka bir klibi de" in reply.content, reply.content
        return
    said = reply.content.partition("Bütün fotoğrafları çıkardım. “")[2]
    words, _, rest = said.partition("” derken neyi kastettiğinden emin olamadım; başka bir klipse")
    row = chat.models.turn["clip_intent_planner"][-1]
    own = [row["attribute"], " ".join(row["source_quote"].split())]
    assert rest and words in own, (words, own, reply.content)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("shape", THROWN_OUT)
async def test_no_photos_is_not_reported_as_not_done(monkeypatch, shape, link) -> None:
    """Failure mode 1. The link is what still ties the row to the ask after a remake."""
    chat = _chat(monkeypatch)
    row = _row(*THROWN_OUT[shape], link)
    _assert_planned_without_photos(chat, await _say(chat, ASK, _extracted(RECORDED), row))
    if link:
        reply = await _say(chat, REMAKE, _extracted(fresh=True), row)
        _assert_planned_without_photos(chat, reply)


@pytest.mark.asyncio
async def test_the_production_chat(monkeypatch) -> None:
    """Failure modes 1 and 4: the three messages of 11:14, 11:17 and 11:21, and the edit."""
    chat = _chat(monkeypatch)
    thrown_out = _row("photos", ASK, "r2")
    _assert_planned_without_photos(chat, await _say(chat, ASK, _extracted(RECORDED), thrown_out))
    reply = await _say(chat, REMAKE, _extracted(fresh=True), thrown_out)
    _assert_planned_without_photos(chat, reply)
    assert [only_video_ask(req) for req in _live(chat)] == [True], _live(chat)

    reply = await _say(chat, PHOTOS_TOO, _extracted(PHOTOS_TOO_ASK, fresh=True))
    assert reply.event_type == "draft_applied", reply.content
    assert _in_edit(chat, chat.strategy) == _photos(chat)
    built = await _rebuild(monkeypatch, chat)
    assert built.photos == _photos_drawn(chat, built) == _photos(chat)


CHANGED_BACK = {
    **PHOTOS_TOO_ASK,
    "operation": "change",
    "target_requirement_id": "r2",
    "expected_version": 2,
}

# What was typed, how the ask is saved, and what the planner quotes of it.
SAVED_IN_OTHER_WORDS = {
    "full-stop": (ASK, f"{ASK}.", ASK),
    "longer": (f"{ASK}, sadece videolar olsun", f"{ASK}, sadece videolar olsun", ASK),
    "shorter": ("Hicbiri fotoğraf kullanma", ASK, "Hicbiri fotoğraf kullanma"),
    "paraphrase": (ASK, "Sadece videolar kullanılsın", ASK),
    "curly": ("Don’t use my pictures", "Don’t use my pictures", "Don’t use my pictures"),
    "no-dots": ("FOTOGRAFLARI KULLANMA", "Fotoğrafları kullanma", "FOTOGRAFLARI KULLANMA"),
}
GERMAN = "Keine Bilder verwenden"


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("case", SAVED_IN_OTHER_WORDS)
async def test_the_ask_saved_in_other_words(monkeypatch, case, link) -> None:
    """Failure mode 6, then the remake after it."""
    typed, saved, quote = SAVED_IN_OTHER_WORDS[case]
    chat = _chat(monkeypatch)
    recorded = {**RECORDED, "description": saved}
    row = _row("still pictures", quote, link)
    _assert_planned_without_photos(chat, await _say(chat, typed, _extracted(recorded), row))
    _assert_planned_without_photos(chat, await _say(chat, REMAKE, _extracted(fresh=True), row))


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("label", ["Fotos", "photos"])
async def test_the_ask_in_a_language_whose_photo_word_is_not_known(
    monkeypatch, label, link
) -> None:
    """Failure mode 18, then the remake after it: the row itself says the photos."""
    chat = _chat(monkeypatch)
    row = _row(label, GERMAN, link)
    recorded = {**RECORDED, "description": GERMAN}
    _assert_planned_without_photos(chat, await _say(chat, GERMAN, _extracted(recorded), row))
    _assert_planned_without_photos(chat, await _say(chat, REMAKE, _extracted(fresh=True), row))


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["photos", None])
async def test_the_ask_saved_twice_once_beside_another(monkeypatch, label) -> None:
    """Failure mode 6: the sentence stands in the other saved ask too."""
    chat = _chat(
        monkeypatch, STANDS, {"id": "r5", "kind": "select", "description": f"{ASK}, neşeli"}
    )
    _assert_planned_without_photos(chat, await _say(chat, ASK, _extracted(), _row(label, ASK)))


@pytest.mark.asyncio
@pytest.mark.parametrize("kept", ["fotoğraf", "photos"], ids=["one-kept", "both-thrown-out"])
async def test_the_one_ask_written_twice(monkeypatch, kept) -> None:
    """Failure mode 8."""
    chat = _chat(monkeypatch)
    rows = (_row(kept, ASK, "r2"), _row("still pictures", ASK, intent_id="i2"))
    _assert_planned_without_photos(chat, await _say(chat, ASK, _extracted(RECORDED), *rows))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("back", "fresh"),
    [(PHOTOS_TOO_ASK, True), (CHANGED_BACK, True), (CHANGED_BACK, False)],
    ids=["added-remake", "changed-remake", "changed"],
)
async def test_the_old_message_read_again_after_the_photos_are_back(
    monkeypatch, back, fresh
) -> None:
    """Failure modes 9 and 11."""
    chat = _chat(monkeypatch)
    row = _row("photos", ASK)
    _assert_planned_without_photos(chat, await _say(chat, ASK, _extracted(RECORDED), row))
    reply = await _say(chat, PHOTOS_TOO, _extracted(back, fresh=fresh), row)
    assert reply.event_type == "draft_applied", reply.content
    assert _in_edit(chat, chat.strategy) == _photos(chat)
    assert "çıkarmamı istediğini anlayamadım" not in reply.content, reply.content


@pytest.mark.asyncio
async def test_the_old_message_with_another_wish_read_again(monkeypatch) -> None:
    """Failure mode 25."""
    chat = _chat(monkeypatch)
    row = _row("photos", ASK)
    wish = {"operation": "add", "kind": "style", "scope": "global", "description": "neşeli olsun"}
    recorded = _extracted({**RECORDED, "description": "Sadece videolar kullanılsın"}, wish)
    _assert_planned_without_photos(chat, await _say(chat, f"{ASK}, neşeli olsun", recorded, row))
    reply = await _say(chat, PHOTOS_TOO, _extracted(CHANGED_BACK, fresh=True), row)
    assert reply.event_type == "draft_applied", reply.content
    assert _in_edit(chat, chat.strategy) == _photos(chat)
    assert "çıkarmamı istediğini anlayamadım" not in reply.content, reply.content


@pytest.mark.asyncio
async def test_the_ask_said_again_in_other_words(monkeypatch) -> None:
    """Failure mode 11."""
    chat = _chat(monkeypatch)
    row = _row("photos", ASK, "r2")
    _assert_planned_without_photos(chat, await _say(chat, ASK, _extracted(RECORDED), row))
    again = {**RECORDED, "expected_version": 2, "description": "Hiç fotoğraf olmasın"}
    reply = await _say(chat, "Hiç fotoğraf olmasın", _extracted(again), row)
    _assert_planned_without_photos(chat, reply)


BLURRY = "bulanık çekimi çıkar"
WALL = "Fotoğraf duvarı olan çekimi çıkar"
BOTH = f"{ASK}, bulanık olan çekimi de çıkar"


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
        (ASK, [_row("blurry shot", "skip the blurry shot", "r5")], [BLURRY]),
        (f"{ASK}, {BLURRY}", [_row("blurry shot", f"{ASK}, {BLURRY}")], [BLURRY]),
        (BOTH, [_row("blurry shot", BOTH)], [BLURRY]),
        (BOTH, [_row("blurry shot", BOTH, "r4")], [BLURRY]),
        (BLURRY, [_row("blurry shot", "skip the blurry shot", "r4")], [BLURRY]),
        # The newest message is the ask, the row may still be about the older one.
        (ASK, [_row("blurry shot", "skip the blurry shot")], [BLURRY]),
        # Its own words name the older ask, whatever it quotes.
        (ASK, [_row("bulanık çekimi", ASK)], [BLURRY]),
        # "videos" is any clip.
        (
            "Karanlık videoları kullanma",
            [_row("videoları", "Karanlık videoları kullanma")],
            ["Karanlık çekimleri çıkar", f"Videoları kullan, {ASK}"],
        ),
        # A clip *with* a photo in it: the planner's link or the quote names that ask.
        (ASK, [_row("photo", "skip the photo wall", "r5")], [WALL]),
        (f"{ASK}, {WALL}", [_row("photo", WALL)], [WALL]),
        # The same, and that ask was never saved.
        (WALL, [_row("photo wall", ASK, "r4")], []),
        # Saved twice, once together with "no photos".
        (BLURRY, [_row("blurry shot", BLURRY)], [BLURRY, f"{ASK}, {BLURRY}"]),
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
        (
            f"{ASK}, {BLURRY}",
            [
                _row("photos", ASK, "r4"),
                _row("blurry shot", "skip the blurry shot", "r4", intent_id="i2"),
            ],
            [],
        ),
    ],
    ids=[
        "own-words",
        "wrong-link",
        "linked",
        "linked-beside-the-ask",
        "quoted",
        "quoted-other-words",
        "quoted-wrong-link",
        "worded-ask",
        "older-worded-ask",
        "older-ask-named",
        "any-clip",
        "photo-wall-linked",
        "photo-wall-quoted",
        "photo-wall-unsaved",
        "saved-twice",
        "beside",
        "beside-dropped",
        "beside-no-quote",
    ],
)
async def test_a_thrown_out_skip_for_other_clips_is_still_said(
    monkeypatch, message, rows, saved
) -> None:
    """Failure modes 2, 7, 12 and 14."""
    others = [{"id": "r5", "kind": "select", "description": text} for text in saved[:1]]
    stands = {**STANDS, "description": saved[1]} if saved[1:] else STANDS
    chat = _chat(monkeypatch, stands, *others)
    has_name = rows[-1]["attribute"] != "photo" or rows[-1]["source_quote"] in message
    _assert_named(chat, await _say(chat, message, _extracted(), *rows), has_name=has_name)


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "saved"),
    [(BOTH, [BLURRY]), (BOTH, []), (BOTH.replace(",", ""), [BLURRY])],
    ids=["both-saved", "one-saved", "no-comma"],
)
async def test_two_skips_in_the_one_message_that_saved_the_ask(monkeypatch, message, saved) -> None:
    """Failure mode 7, in the turn that records "no photos"."""
    chat = _chat(monkeypatch)
    others = [
        {"operation": "add", "kind": "select", "scope": "global", "description": text}
        for text in saved
    ]
    row = _row("blurry shot", message, "r2")
    _assert_named(chat, await _say(chat, message, _extracted(RECORDED, *others), row))


@pytest.mark.asyncio
@pytest.mark.parametrize("between", ["\n", " - ", " "], ids=["line-break", "dash", "space"])
async def test_an_unsaved_skip_beside_the_ask_is_still_said(monkeypatch, between) -> None:
    """Failure mode 10, then the remake after it."""
    chat = _chat(monkeypatch)
    row = _row("blurry shot", BLURRY)
    _assert_named(chat, await _say(chat, f"{ASK}{between}{BLURRY}", _extracted(RECORDED), row))
    _assert_named(chat, await _say(chat, REMAKE, _extracted(fresh=True), row))


@pytest.mark.asyncio
async def test_the_ask_said_again_but_not_saved(monkeypatch) -> None:
    """Failure mode 13."""
    chat = _chat(monkeypatch, {**STANDS, "status": "superseded"})
    reply = await _say(chat, ASK, _extracted(), _row("photos", ASK))
    _assert_said_nothing_was_left_out(reply)
    assert _in_edit(chat, chat.strategy) == _photos(chat)


STADIUM = "stadyum videosunu da çıkar"
NOT_THEIRS = "skip that one clip"
TWO_IN_ONE = {
    "english": ("Don't use photos, and leave out the stadium video", "leave out the stadium video"),
    "turkish": (f"{ASK}, {STADIUM}", STADIUM),
    "no-comma": (f"{ASK} {STADIUM}", STADIUM),
    "english-no-comma": (
        "Don't use photos leave out the stadium video",
        "leave out the stadium video",
    ),
    "dash": (f"{ASK} - {STADIUM}", STADIUM),
    "other-verbs": ("Fotoğraf olmasın stadyum videosu da olmasın", "stadyum videosu da olmasın"),
    "no-verbs": ("No photos no stadium video", "no stadium video"),
    "german": ("Keine Fotos und kein Stadionvideo", "kein Stadionvideo"),
}


def _assert_said(chat, reply, label: str = "stadium video") -> None:  # noqa: ANN001
    """A skip the parser kept is asked about, one it threw out is reported."""
    if reply.event_type == "assistant_response":
        _assert_asked_what_to_leave_out(chat, reply, label)
    else:
        _assert_named(chat, reply)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("quoted", ["own-half", "whole", "not-theirs", "photo-half"])
@pytest.mark.parametrize("case", TWO_IN_ONE)
async def test_the_second_skip_of_one_saved_ask_is_still_said(
    monkeypatch, case, quoted, link
) -> None:
    """Failure mode 15, then the remake after it, with the label in the creator's words."""
    message, half = TWO_IN_ONE[case]
    quote = {
        "own-half": half,
        "whole": message,
        "not-theirs": NOT_THEIRS,
        "photo-half": message.removesuffix(half).removesuffix("and ").rstrip(" ,-"),
    }[quoted]
    label = "stadyum videosu" if "stadyum" in message else "stadium video"
    chat = _chat(monkeypatch)
    row = _row("stadium video", quote, link)
    reply = await _say(chat, message, _extracted({**RECORDED, "description": message}), row)
    _assert_said(chat, reply, "stadium video")
    row = _row(label, quote, link)
    _assert_said(chat, await _say(chat, REMAKE, _extracted(fresh=True), row), label)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        *(TWO_IN_ONE[case][0] for case in ("english", "turkish", "no-comma", "english-no-comma")),
        "Fotoğraf olmasın - stadyum videosu da olmasın",
        TWO_IN_ONE["german"][0],
    ],
    ids=["english", "turkish", "no-comma", "english-no-comma", "dash", "german"],
)
async def test_a_row_with_no_words_that_quotes_both_skips_is_still_said(
    monkeypatch, message
) -> None:
    """Failure mode 15, for a row that does not say which half it is."""
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": message})
    _assert_named(chat, await _say(chat, message, recorded, _row(None, message)))


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["stadyum çekimi", "stadium shot", None])
async def test_a_second_skip_saved_as_an_ask_of_its_own_is_still_said(monkeypatch, label) -> None:
    """Failure mode 7, with no mark between the two and a photo word that is not known."""
    message = "Görsel olmasın stadyum çekimini kullanma"
    chat = _chat(monkeypatch)
    other = {"operation": "add", "kind": "select", "scope": "global"}
    recorded = _extracted(
        {**RECORDED, "description": "Görsel olmasın"},
        {**other, "description": "stadyum çekimini kullanma"},
    )
    reply = await _say(chat, message, recorded, _row(label, message))
    _assert_said(chat, reply, label or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("quote", ["videolar", "Karanlık videolar olmasın"])
async def test_a_skip_that_names_only_the_videos_is_still_said(monkeypatch, quote) -> None:
    """Failure mode 14: "videolar" stands in the ask, and is not what it leaves out."""
    stands = {**STANDS, "description": "Sadece videolar kalsın"}
    chat = _chat(monkeypatch, stands)
    row = _row("videolar", quote)
    _assert_named(chat, await _say(chat, "Karanlık videolar olmasın", _extracted(), row))


@pytest.mark.asyncio
async def test_the_photos_named_in_the_creators_words_with_a_quote_that_is_not_theirs(
    monkeypatch,
) -> None:
    """Failure mode 1, for a photo word with an ending."""
    ask = "Fotoğrafları kullanma"
    chat = _chat(monkeypatch)
    row = _row("fotoğrafları", "Don't use photos", "r2")
    reply = await _say(chat, ask, _extracted({**RECORDED, "description": ask}), row)
    _assert_planned_without_photos(chat, reply)


@pytest.mark.asyncio
@pytest.mark.parametrize("quoted", ["own-half", "whole", "photo-half"])
async def test_a_second_skip_that_has_the_word_photo_is_still_said(monkeypatch, quoted) -> None:
    """Failure mode 15: a clip *with* a photo in it is a video."""
    half = "leave out the clip of the photo wall"
    message = f"Don't use photos, and {half}"
    chat = _chat(monkeypatch)
    quote = {"own-half": half, "whole": message, "photo-half": "Don't use photos"}[quoted]
    saved = "Don't use photos" if quoted == "photo-half" else message
    row = _row("photo wall", quote, "r2")
    reply = await _say(chat, message, _extracted({**RECORDED, "description": saved}), row)
    _assert_said(chat, reply, "photo wall")


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize(
    "quote", ["skip the clip from the stadium", ASK], ids=["not-theirs", "photo"]
)
async def test_a_second_skip_the_brief_lost_is_still_said(monkeypatch, quote, link) -> None:
    """Failure mode 16, then the remake after it."""
    chat = _chat(monkeypatch)
    row = _row("stadium video", quote, link)
    _assert_said(chat, await _say(chat, f"{ASK}, {STADIUM}", _extracted(RECORDED), row))
    _assert_said(chat, await _say(chat, REMAKE, _extracted(fresh=True), row))


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("quoted", ["half", "whole", "not-theirs"])
async def test_both_halves_about_the_photos(monkeypatch, quoted, link) -> None:
    """Failure mode 17."""
    message = f"{ASK}, sadece videolar olsun"
    quote = {"half": ASK, "whole": message, "not-theirs": "Don't use photos"}[quoted]
    chat = _chat(monkeypatch)
    row = _row("photos", quote, link)
    reply = await _say(chat, message, _extracted({**RECORDED, "description": message}), row)
    _assert_planned_without_photos(chat, reply)
    _assert_planned_without_photos(chat, await _say(chat, REMAKE, _extracted(fresh=True), row))


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("label", ["Bilder", None])
async def test_a_row_nothing_known_ties_to_the_photos_is_said(monkeypatch, label, link) -> None:
    """Failure mode 19: "Bilder" may be anything here, so Kria does not call it done."""
    chat = _chat(monkeypatch)
    row = _row(label, GERMAN, link)
    recorded = {**RECORDED, "description": GERMAN}
    _assert_said(chat, await _say(chat, GERMAN, _extracted(recorded), row), label or "")


# One saved ask, two skips, and nothing between them that the code knows: (ask, the other half,
# the creator's words for the other clip).
UNREAD = {
    "german": ("Keine Bilder kein Stadionvideo", "kein Stadionvideo", "Stadionvideo"),
    "dutch": ("Geen beelden geen stadionclip", "geen stadionclip", "stadionclip"),
    "japanese": ("写真なし スタジアムなし", "スタジアムなし", "スタジアム"),
    "french": ("Pas de photos pas la vidéo du stade", "pas la vidéo du stade", "vidéo du stade"),
    "turkish": (
        "Fotoğraf olmasın stadyum videosu da olmasın",
        "stadyum videosu da olmasın",
        "stadyum videosu",
    ),
    "english": ("No photos no stadium video", "no stadium video", "stadium video"),
    "one-verb": ("Don't use photos stadium video", "stadium video", "stadium video"),
    "turkish-one-verb": (
        "Fotoğrafları stadyum videosunu kullanma",
        "stadyum videosunu kullanma",
        "stadyum videosunu",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("quoted", ["own-half", "whole"])
@pytest.mark.parametrize("label", ["theirs", "stadium video", "videos", None])
@pytest.mark.parametrize("case", UNREAD)
async def test_a_second_skip_in_an_ask_the_code_cannot_read_is_said(
    monkeypatch, case, label, quoted, link
) -> None:
    """Failure modes 19 to 21, then the remake after it."""
    message, half, theirs = UNREAD[case]
    label = theirs if label == "theirs" else label
    chat = _chat(monkeypatch)
    row = _row(label, {"own-half": half, "whole": message}[quoted], link)
    reply = await _say(chat, message, _extracted({**RECORDED, "description": message}), row)
    _assert_said(chat, reply, label or "")
    _assert_said(chat, await _say(chat, REMAKE, _extracted(fresh=True), row), label or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("quoted", ["own-half", "whole"])
@pytest.mark.parametrize(
    ("message", "half", "label"),
    [
        ("No photos no photo wall clip", "no photo wall clip", "photo wall"),
        ("Don't use photos picnic video", "picnic video", "picnic"),
    ],
    ids=["photo-wall", "picnic"],
)
async def test_a_clip_with_a_photo_in_an_ask_the_code_cannot_read_is_said(
    monkeypatch, message, half, label, quoted
) -> None:
    """Failure mode 20: the row has a photo word (or looks like one), and is about a video."""
    chat = _chat(monkeypatch)
    row = _row(label, {"own-half": half, "whole": message}[quoted], "r2")
    reply = await _say(chat, message, _extracted({**RECORDED, "description": message}), row)
    _assert_said(chat, reply, label)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize(
    ("label", "quote"),
    [
        ("videos", "Don't use photos"),
        ("videolar", "Don't use photos"),
        (None, "leave out"),
        (None, ", leave out"),
        (None, "leave out the"),
    ],
)
async def test_a_row_that_does_not_say_the_photos_is_said(monkeypatch, label, quote, link) -> None:
    """Failure mode 24."""
    message = "Don't use photos , leave out the videos from the stadium"
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": message})
    _assert_named(chat, await _say(chat, message, recorded, _row(label, quote, link)))


@pytest.mark.asyncio
async def test_a_photo_ask_that_was_never_saved_is_said_in_a_later_turn_too(monkeypatch) -> None:
    """Failure mode 22."""
    chat = _chat(monkeypatch)
    row = _row("photos", ASK)
    _assert_said_nothing_was_left_out(await _say(chat, ASK, _extracted(), row))
    reply = await _say(chat, REMAKE, _extracted(), row)
    _assert_said_nothing_was_left_out(reply)
    assert _in_edit(chat, chat.strategy) == _photos(chat)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize(
    ("ask", "label"),
    [
        ("Don't use any photos", "any photos"),
        ("Hiçbir fotoğrafı kullanma", "hiçbir fotoğrafı"),
        ("Skip the photos", "the photos"),
    ],
    ids=["any", "turkish-any", "the"],
)
async def test_the_photos_in_the_creators_words_are_not_asked_about(
    monkeypatch, ask, label, link
) -> None:
    """Failure mode 23, then the remake after it."""
    chat = _chat(monkeypatch)
    row = _row(label, ask, link)
    recorded = _extracted({**RECORDED, "description": ask})
    _assert_planned_without_photos(chat, await _say(chat, ask, recorded, row))
    _assert_planned_without_photos(chat, await _say(chat, REMAKE, _extracted(fresh=True), row))


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("quoted", ["own-half", "whole"])
@pytest.mark.parametrize("labelled", [True, False], ids=["labelled", "no-label"])
@pytest.mark.parametrize("saved", ["together", "photos-only"])
@pytest.mark.parametrize(
    ("photos", "half", "label"),
    [
        (ASK, "fotoğrafçıyı çıkar", "fotoğrafçıyı"),
        (ASK, "fotoğrafçıyı kullanma", "fotoğrafçı"),
        ("Don't use photos", "skip photographer", "photographer"),
        ("Don't use pictures", "skip photobooth", "photobooth"),
        ("Keine Fotos", "keine Fotowand", "Fotowand"),
    ],
    ids=["photographer-tr", "photographer-tr-stem", "photographer", "photobooth", "german"],
)
@pytest.mark.parametrize("between", [", ", " "], ids=["comma", "line-break"])
async def test_a_clip_whose_name_starts_like_a_photo_word_is_said(
    monkeypatch, between, photos, half, label, saved, labelled, quoted, link
) -> None:
    """Failure mode 26."""
    message = f"{photos}{between}{half}"
    chat = _chat(monkeypatch)
    row = _row(label if labelled else None, half if quoted == "own-half" else message, link)
    recorded = {**RECORDED, "description": message if saved == "together" else photos}
    reply = await _say(chat, message, _extracted(recorded), row)
    _assert_said(chat, reply, label if labelled else "")


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize(
    ("message", "label", "quote"),
    [
        ("Leave out photos photo wall clip", "photo wall", "photo wall clip"),
        ("Leave out photos photo wall clip", "photo wall", None),
        ("Leave out photos photo wall clip", None, None),
        ("Don't use stadium video photos", "stadium video", None),
        ("Don't use stadium video photos", None, None),
        ("Don't use stadium, photos", "stadium photos", None),
        ("Don't use stadium/photos", "stadium photos", None),
        ("Leave the stadium video out and leave out photos", None, None),
        ("Stadyum videosunu fotoğrafları kullanma", None, None),
    ],
)
async def test_a_list_behind_one_verb_is_said(monkeypatch, message, label, quote, link) -> None:
    """Failure mode 27."""
    chat = _chat(monkeypatch)
    row = _row(label, quote or message, link)
    reply = await _say(chat, message, _extracted({**RECORDED, "description": message}), row)
    _assert_said(chat, reply, label or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ask", "half"),
    [
        ("Leave out photos / the photo wall clip", "the photo wall clip"),
        ("Leave out photos plus the photo wall clip", "the photo wall clip"),
        ("Leave out photos und the photo wall clip", "the photo wall clip"),
        ("Don't use photos skip the photo wall clip", "skip the photo wall clip"),
        (f"{ASK} {WALL}", WALL),
    ],
    ids=["mark", "joining-word", "other-joining-word", "verb", "turkish-verb"],
)
async def test_a_photos_row_that_quotes_the_other_half_is_said(monkeypatch, ask, half) -> None:
    """Failure mode 28."""
    other = {"operation": "add", "kind": "select", "scope": "global", "description": half}
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": ask}, other)
    _assert_said(chat, await _say(chat, ask, recorded, _row("photos", half)), "photos")


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize(
    ("ask", "label"),
    [
        ("Fotoğraf duvarını kullanma", "fotoğraf duvarını"),
        ("Skip photo wall", "photo wall"),
        ("Stadyumu kullanma", "stadyumu"),
    ],
    ids=["photo-wall-tr", "photo-wall", "stadium"],
)
async def test_a_skip_misread_as_no_photos_is_said(monkeypatch, ask, label, link) -> None:
    """Failure mode 29."""
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": ask})
    _assert_said(chat, await _say(chat, ask, recorded, _row(label, ask, link)), label)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
async def test_the_photos_in_the_saved_words_beside_another_wish(monkeypatch, link) -> None:
    """Failure mode 30."""
    ask = "Don't use any photos"
    wish = {
        "operation": "add",
        "kind": "style",
        "scope": "global",
        "description": "keep it cheerful",
    }
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": ask}, wish)
    reply = await _say(chat, f"{ask}, keep it cheerful", recorded, _row("any photos", ask, link))
    _assert_planned_without_photos(chat, reply)
