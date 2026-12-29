"""KRI-1950: a "photo" row that quotes another clip is said, a "no photos" in two parts is not.

The chat, its seams and its helpers are those of `test_kri1950_dropped_photo_skip_postgres`, which
holds failure modes 1 to 30 of its own list. The numbers here are the ones of the PR's reviews.

Asked in the Gatekeeper review of `f49745efd` (2026-12-29), written before their fix:
20. A label that names only photos hides a skip whose quote is about a different clip ("photo"
    quoting "Fotoğraf duvarı olan çekimi çıkar"), when that wall ask was never saved.
21. On a two-part ask ("Fotoğrafları kullanma, sadece videolar olsun"), a kept row labelled
    "fotoğrafları" no longer counts as settled, so Kria asks again which clips it means.
Asked in the Gatekeeper re-review of `c072aed59` (2026-12-29), written before their fix:
22. The wall skip shares the "no photos" message ("Fotoğraf kullanma, fotoğraf duvarı olan
    çekimi çıkar"), only the photos half is saved or both halves are saved as one ask, and a
    photo label quoting the wall half goes silent.
23. A word that only starts like a photo noun ("photographer", "fotoğrafçı", "pho") is taken
    for the photos, so an unlinked skip of that word is settled while "no photos" stands.
Asked in the Gatekeeper re-review of `81d13216d` (2026-12-29), written before their fix:
24. A second skip whose verb is not one `_is_exclusion_ask` knows ("istemiyorum", "olmasın",
    "kaldır", "sil") shares the "no photos" message, and a photo label quoting that half
    goes silent.
25. An ordinary two-part "no photos" ask ("Don't use any photos, only videos", "Hiç fotoğraf
    kullanma, sadece videolar olsun", "Fotoğraflarımı kullanma, sadece videolar olsun") is
    no longer settled, so the false "couldn't tell" message comes back.
Asked in the Gatekeeper re-review of `16942cd6e` (2026-12-29), written before their fix:
26. A second skip whose verb is not on any list ("delete", "take out", "çıkart",
    "kullanmayın") shares the "no photos" message, and a photo label quoting that half,
    or the whole mixed message, goes silent.
27. A very common two-part "no photos" ask ("No photos, only videos", "I don't want any
    photos, only videos", "Hiçbir fotoğrafı kullanma, sadece videolar olsun") is not
    settled, so the false "couldn't tell" message comes back.
Written with the rule that joins both versions of the fix, before it:
28. The message has one photo word, and it only describes the other clip ("only videos, and skip the
    clip with the photos", "delete the photo wall clip"): a "photo" row that quotes it goes silent.
29. Two skips with no mark between them ("Fotoğraf olmasın fotoğraf duvarı olan çekim olmasın").
30. A label that is only a piece of a photo noun, or starts like one, quotes the photos ask itself.
31. "Only use my videos except the stadium one": the stadium is hidden behind the videos.
32. A row with no label quotes "No photos, only videos" and is said, or quotes "No photos, delete
    the stadium clip" and is not.
33. Usual ways to say it bring the sentence back: another verb, "lütfen", "in this video", capitals.
34. A photo label with a quote the creator never wrote, about another clip ("skip the photo wall").
35. While "no photos" stands, the sentence says that nothing was left out. Or it does not say which
    skip it means, calls it "photo", repeats a whole long message, or is said in the wrong language.
36. A skip the parser kept cannot be asked about (the clip picker is off): same as 35.
37. A guided voiceover keeps its photos, and Kria says that she left them all out.
Found by breaking each condition of that rule once, written before their fix or as its missing test:
38. A photo label quotes a half with no photo word in it ("leave out the stadium video").
39. The row quotes the "only videos" half, or nothing, and the sentence is back.
40. A label that is only a small word beside the photos ("any") also fits the other skip.
41. A photo label quotes a whole ask whose photo word is not known, and which holds a second skip.
42. The exception follows "only videos" with no mark between them.
43. A row with no label and no quote says nothing at all, or only its link says that "photo" is the
    photo wall, and it is taken for the photos.
44. The ask is an older turn's, in a language whose photo word is not known: only its saved words
    say that the row quotes it.
45. The planner names the clip in another language than the creator, and Kria says that name back.
    Or it writes the skip twice, and Kria names it twice.
Asked in Tadic's review of `a15543120` (2026-12-29), written before their fix:
46. A second ask of one or two words follows "only video" ("only video except stadium", "sadece
    video stadyum hariç"), and a row with no label or a photo label that quotes it goes silent.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.config import settings
from app.database import sync_session
from app.kria import planner
from app.kria.brief import CreativeBrief
from app.models import CreationThread
from tests.kria.test_kri945_global_text_journey import (  # noqa: F401
    _dispose_async_engine,  # autouse
    _flags,  # autouse: the production profile
)
from tests.kria.test_kri1936_no_photos_remake_postgres import (
    NO_PHOTOS_ROW,
    REMAKE,
    _assert_planned_without_photos,
    _chat,
    _extracted,
    _say,
)
from tests.kria.test_kri1950_dropped_photo_skip_postgres import (  # noqa: F401
    ASK,
    BLURRY,
    RECORDED,
    STANDS,
    WALL,
    _assert_named,
    _assert_said,
    _row,
    _saved_in_earlier_turns,  # autouse
)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r4", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("label", ["photo", "fotoğraf", "photos"])
async def test_a_photo_label_whose_quote_is_another_clip_is_still_said(
    monkeypatch, label, link
) -> None:
    """Failure mode 20: the wall ask was never saved, so only the quote can tell."""
    chat = _chat(monkeypatch, STANDS)
    row = _row(label, WALL, link)
    _assert_said(chat, await _say(chat, WALL, _extracted(), row), label)


TWO_PART_PHOTOS = "Fotoğrafları kullanma, sadece videolar olsun"


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize(
    "quote",
    ["fotoğrafları", "Fotoğrafları kullanma", TWO_PART_PHOTOS],
    ids=["label", "photo-half", "whole"],
)
async def test_an_inflected_photo_label_on_a_two_part_ask_is_settled(
    monkeypatch, quote, link
) -> None:
    """Failure mode 21, then the remake after it."""
    chat = _chat(monkeypatch)
    row = _row("fotoğrafları", quote, link)
    recorded = _extracted({**RECORDED, "description": TWO_PART_PHOTOS})
    _assert_planned_without_photos(chat, await _say(chat, TWO_PART_PHOTOS, recorded, row))
    _assert_planned_without_photos(chat, await _say(chat, REMAKE, _extracted(fresh=True), row))


WALL_HALF = "fotoğraf duvarı olan çekimi çıkar"
MIXED_WALL = f"{ASK}, {WALL_HALF}"


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("label", ["photo", "fotoğraf", "photos"])
@pytest.mark.parametrize("saved", [ASK, MIXED_WALL], ids=["photo-half", "both-halves"])
async def test_a_wall_skip_that_shares_the_no_photos_message_is_still_said(
    monkeypatch, saved, label, link
) -> None:
    """Failure mode 22: the wall words stand in the same message as the photos ask."""
    chat = _chat(monkeypatch)
    row = _row(label, WALL_HALF, link)
    recorded = _extracted({**RECORDED, "description": saved})
    _assert_said(chat, await _say(chat, MIXED_WALL, recorded, row), label)


PHOTOGRAPHER = {
    "photographer": ("Don't use photos", "Don't use the photographer"),
    "fotoğrafçı": (ASK, "Fotoğrafçıyı kullanma"),
    "photobooth": ("Don't use photos", "Don't use the photobooth"),
    "pho": ("Don't use photos", "Don't use pho"),
    "fotokopi": (ASK, "Fotokopiyi kullanma"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r4", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("label", list(PHOTOGRAPHER))
async def test_a_word_that_only_starts_like_a_photo_is_still_said(monkeypatch, label, link) -> None:
    """Failure mode 23: "no photos" stands, and the skip names something else."""
    photos, message = PHOTOGRAPHER[label]
    chat = _chat(monkeypatch, {**STANDS, "description": photos})
    _assert_said(chat, await _say(chat, message, _extracted(), _row(label, message, link)), label)


OTHER_VERB_WALL = {
    "istemiyorum": "fotoğraf duvarı olan çekimi istemiyorum",
    "olmasin": "fotoğraf duvarı olan çekim olmasın",
    "kaldir": "fotoğraf duvarı olan çekimi kaldır",
    "sil": "fotoğraf duvarı olan çekimi sil",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("verb", list(OTHER_VERB_WALL))
@pytest.mark.parametrize("saved", ["photo-half", "both-halves"])
async def test_a_wall_skip_with_another_verb_is_still_said(monkeypatch, saved, verb, link) -> None:
    """Failure mode 24: the second skip uses a verb `_is_exclusion_ask` does not know."""
    half = OTHER_VERB_WALL[verb]
    message = f"{ASK}, {half}"
    chat = _chat(monkeypatch)
    description = ASK if saved == "photo-half" else message
    row = _row("fotoğraf", half, link)
    recorded = _extracted({**RECORDED, "description": description})
    _assert_said(chat, await _say(chat, message, recorded, row), "fotoğraf")


ORDINARY_TWO_PART = {
    "any": ("Don't use any photos, only videos", "Don't use any photos"),
    "hic": ("Hiç fotoğraf kullanma, sadece videolar olsun", "Hiç fotoğraf kullanma"),
    "mine": ("Fotoğraflarımı kullanma, sadece videolar olsun", "Fotoğraflarımı kullanma"),
    "lutfen": ("Lütfen fotoğraf kullanma, sadece videolar olsun", "Lütfen fotoğraf kullanma"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("case", list(ORDINARY_TWO_PART))
async def test_an_ordinary_two_part_photo_ask_is_settled(monkeypatch, case, link) -> None:
    """Failure mode 25, then the remake after it."""
    message, half = ORDINARY_TWO_PART[case]
    chat = _chat(monkeypatch)
    row = _row("photos", half, link)
    recorded = _extracted({**RECORDED, "description": message})
    _assert_planned_without_photos(chat, await _say(chat, message, recorded, row))
    _assert_planned_without_photos(chat, await _say(chat, REMAKE, _extracted(fresh=True), row))


UNLISTED_VERB_WALL = {
    "delete": ("Don't use photos", "delete the photo wall clip"),
    "take-out": ("Don't use photos", "take out the photo wall clip"),
    "cikart": (ASK, "fotoğraf duvarı olan çekimi çıkart"),
    "kullanmayin": (ASK, "fotoğraf duvarı olan çekimi kullanmayın"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("quoted", ["wall-half", "whole"])
@pytest.mark.parametrize("verb", list(UNLISTED_VERB_WALL))
@pytest.mark.parametrize("saved", ["photo-half", "both-halves"])
async def test_a_wall_skip_with_an_unlisted_verb_is_still_said(
    monkeypatch, saved, verb, quoted, link
) -> None:
    """Failure mode 26: the second skip uses a verb no list knows."""
    photos, half = UNLISTED_VERB_WALL[verb]
    joiner = ", and " if photos.startswith("Don't") else ", "
    message = f"{photos}{joiner}{half}"
    chat = _chat(monkeypatch)
    description = photos if saved == "photo-half" else message
    quote = half if quoted == "wall-half" else message
    row = _row("photo" if photos.startswith("Don't") else "fotoğraf", quote, link)
    recorded = _extracted({**RECORDED, "description": description})
    _assert_said(chat, await _say(chat, message, recorded, row), row["attribute"])


COMMON_TWO_PART = {
    "no": ("No photos, only videos", "No photos"),
    "i-dont": ("I don't want any photos, only videos", "I don't want any photos"),
    "hicbir": ("Hiçbir fotoğrafı kullanma, sadece videolar olsun", "Hiçbir fotoğrafı kullanma"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("quoted", ["photo-half", "whole"])
@pytest.mark.parametrize("case", list(COMMON_TWO_PART))
async def test_a_common_two_part_photo_ask_is_settled(monkeypatch, case, quoted, link) -> None:
    """Failure mode 27, then the remake after it."""
    message, half = COMMON_TWO_PART[case]
    chat = _chat(monkeypatch)
    row = _row("photos", half if quoted == "photo-half" else message, link)
    recorded = _extracted({**RECORDED, "description": message})
    _assert_planned_without_photos(chat, await _say(chat, message, recorded, row))
    _assert_planned_without_photos(chat, await _say(chat, REMAKE, _extracted(fresh=True), row))


# One photo word in the whole message, and it describes the clip to leave out.
DESCRIBED = {
    "wall": ("Only videos", "delete the photo wall clip"),
    "wall-last": ("Only videos", "delete the photo wall"),
    "wall-hyphen": ("Only videos", "skip the photo-wall clip"),
    "wall-of": ("Only videos", "skip the wall of photos"),
    "clip-with": ("Only videos", "skip clips with photos"),
    "wall-tr": ("Sadece videolar olsun", "fotoğraf duvarı olan çekimi sil"),
    "clip-with-tr": ("Sadece videolar olsun", "fotoğrafların olduğu klibi çıkar"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("label", ["photo", "photos", "fotoğraf"])
@pytest.mark.parametrize("case", list(DESCRIBED))
async def test_the_only_photo_word_describes_the_other_clip(monkeypatch, case, label, link) -> None:
    """Failure mode 28."""
    videos, half = DESCRIBED[case]
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": videos})
    reply = await _say(chat, f"{videos}, {half}", recorded, _row(label, half, link))
    _assert_said(chat, reply, label)


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", ["photo-half", "both-halves"])
@pytest.mark.parametrize("quoted", ["wall-half", "whole"])
async def test_two_skips_with_no_mark_between_them(monkeypatch, quoted, saved) -> None:
    """Failure mode 29, and the row about the photos beside it is silent."""
    photos, wall = "Fotoğraf olmasın", "fotoğraf duvarı olan çekim olmasın"
    message = f"{photos} {wall}"
    recorded = _extracted({**RECORDED, "description": photos if saved == "photo-half" else message})
    quote = wall if quoted == "wall-half" else message
    chat = _chat(monkeypatch)
    _assert_said(chat, await _say(chat, message, recorded, _row("fotoğraf", quote)), "fotoğraf")
    chat = _chat(monkeypatch)
    reply = await _say(chat, message, recorded, _row("fotoğraf", photos))
    _assert_planned_without_photos(chat, reply)


@pytest.mark.asyncio
@pytest.mark.parametrize("quote", [ASK, "Don't use photos"])
@pytest.mark.parametrize(
    "label", ["photographer", "photobooth", "fotoğrafçı", "fotokopi", "pho", "ima", "stil"]
)
async def test_a_piece_of_a_photo_noun_is_never_the_photos(monkeypatch, label, quote) -> None:
    """Failure mode 30."""
    chat = _chat(monkeypatch, {**STANDS, "description": quote})
    _assert_said(chat, await _say(chat, quote, _extracted(), _row(label, quote)), label)


EXCEPT = "Only use my videos except the stadium one"


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("quote", [EXCEPT, "except the stadium one"], ids=["whole", "own-half"])
@pytest.mark.parametrize("label", ["stadium", "stadium video", "videos", None])
async def test_the_exception_to_only_videos_is_said(monkeypatch, label, quote, link) -> None:
    """Failure mode 31."""
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": EXCEPT})
    _assert_said(chat, await _say(chat, EXCEPT, recorded, _row(label, quote, link)), label or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize(
    ("message", "silent"),
    [
        ("No photos, only videos", True),
        ("I don't want any photos, only videos", True),
        (f"{ASK}, sadece videolar olsun", True),
        ("Fotoğraf istemiyorum, sadece videolar", True),
        ("No photos, delete the stadium clip", False),
        ("No photos, not this video", False),
        (f"{ASK}, stadyum klibini sil", False),
        (f"{ASK}, sadece stadyum videosu olmasın", False),
    ],
)
async def test_a_row_with_no_label_and_the_whole_message(
    monkeypatch, message, silent, link
) -> None:
    """Failure mode 32, then the remake after it."""
    chat = _chat(monkeypatch)
    row = _row(None, message, link)
    check = _assert_planned_without_photos if silent else _assert_named
    recorded = _extracted({**RECORDED, "description": message})
    check(chat, await _say(chat, message, recorded, row))
    check(chat, await _say(chat, REMAKE, _extracted(fresh=True), row))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ask",
    [
        "Fotoğraf olmasın",
        "Fotoğraf kullanılmasın",
        TWO_PART_PHOTOS,
        "FOTOĞRAF İSTEMİYORUM",
        "Fotoğraf kullanmayın",
        "Fotoğraf kullanma lütfen",
        "Bu videoda fotoğraf kullanma",
        "Resimleri çıkar",
        "Please don't use any photos",
        "Leave the photos out",
        "Don't use photos in this video",
        "No pics please",
        "Don't use photos, pick only videos",
    ],
)
async def test_the_usual_ways_to_say_no_photos_are_silent(monkeypatch, ask) -> None:
    """Failure mode 33, also when it is said again and not saved again."""
    chat = _chat(monkeypatch)
    row = _row("photos", ask)
    recorded = _extracted({**RECORDED, "description": "Sadece videolar kullanılsın"})
    _assert_planned_without_photos(chat, await _say(chat, ask, recorded, row))
    _assert_planned_without_photos(chat, await _say(chat, ask, _extracted(), row))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "named", "unnamed"),
    [
        (
            "tr",
            "Bütün fotoğrafları çıkardım. “stadium video” derken neyi kastettiğinden emin"
            " olamadım; başka bir klipse hangisi olduğunu söyle.",
            "Bütün fotoğrafları çıkardım. Başka bir klibi de kastettiysen hangisi olduğunu söyle.",
        ),
        (
            "en",
            "I left all the photos out. I wasn't sure what you meant by “stadium video”, so if"
            " that's another clip, tell me which one.",
            "I left all the photos out. If you meant another clip too, tell me which one.",
        ),
        (
            "de",
            "Ich habe alle Fotos weggelassen. Ich war mir nicht sicher, was du mit “stadium video”"
            " meinst. Falls das ein anderer Clip ist, sag mir, welcher.",
            "Ich habe alle Fotos weggelassen. Falls du noch einen anderen Clip gemeint hast, sag"
            " mir, welchen.",
        ),
    ],
)
async def test_the_sentence_says_what_is_true(monkeypatch, language, named, unnamed) -> None:
    """Failure modes 34 and 35."""
    message = "No photos no stadium video"
    recorded = _extracted({**RECORDED, "description": message})
    for row, sentence in (
        (_row("stadium video", "skip the stadium video"), named),
        (_row("photo", "skip the photo wall"), unnamed),
    ):
        chat = _chat(monkeypatch)
        with sync_session() as db:
            thread = db.get(CreationThread, chat.thread_id, with_for_update=True)
            thread.state = {**thread.state, "reply_language": language}
            db.commit()
        reply = await _say(chat, message, recorded, row)
        assert reply.event_type == "draft_applied", reply.content
        assert sentence in reply.content, reply.content


@pytest.mark.asyncio
async def test_a_long_message_is_not_repeated_whole(monkeypatch) -> None:
    """Failure mode 35."""
    message = f"{ASK}, " + ", ".join(["güneşin battığı o uzun sahneyi de kaldır"] * 8)
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": ASK})
    reply = await _say(chat, message, recorded, _row(None, message))
    said = reply.content.partition("“")[2].partition("”")[0]
    assert said.startswith(ASK) and said.endswith("…") and len(said) <= 120, reply.content


@pytest.mark.asyncio
async def test_a_kept_skip_that_cannot_be_asked_about_is_named(monkeypatch) -> None:
    """Failure mode 36."""
    monkeypatch.setattr(settings, "kria_clip_selection_questions_enabled", False)
    chat = _chat(monkeypatch)
    message = f"{ASK}, bulanık çekim olmasın"
    row = _row("bulanık çekim", "bulanık çekim olmasın")
    _assert_named(chat, await _say(chat, message, _extracted(RECORDED), row))


@pytest.mark.parametrize(("contract", "out"), [(None, True), ("guided_voiceover_v1", False)])
def test_a_guided_voiceover_that_keeps_its_photos_is_not_said_to_have_none(contract, out) -> None:
    """Failure mode 37."""
    brief = CreativeBrief.model_validate(
        {"requirements": [{**NO_PHOTOS_ROW, "id": "r1", "scope": "global"}]}
    )
    strategy = SimpleNamespace(execution_contract=contract)
    assert planner._photos_left_out(strategy, brief) is out


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize("label", ["photo", "photos", "fotoğraf"])
@pytest.mark.parametrize(
    ("photos", "half"),
    [
        ("Don't use photos", "leave out the stadium video"),
        (ASK, "stadyum videosunu çıkar"),
        ("Keine Fotos", "kein Stadionvideo"),
    ],
)
async def test_a_photo_label_that_quotes_the_other_half_is_said(
    monkeypatch, photos, half, label, link
) -> None:
    """Failure mode 38, with both halves in one saved ask."""
    message = f"{photos}, {half}"
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": message})
    _assert_said(chat, await _say(chat, message, recorded, _row(label, half, link)), label)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize(
    ("message", "label", "quote"),
    [
        ("No photos, only videos", "photos", "only videos"),
        ("No photos, only videos", None, "only videos"),
        (TWO_PART_PHOTOS, "fotoğrafları", "sadece videolar olsun"),
        (TWO_PART_PHOTOS, None, "sadece videolar olsun"),
        (ASK, "photos", ""),
    ],
)
async def test_the_only_videos_half_is_the_photos_too(
    monkeypatch, message, label, quote, link
) -> None:
    """Failure mode 39."""
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": message})
    reply = await _say(chat, message, recorded, _row(label, quote, link))
    _assert_planned_without_photos(chat, reply)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "label"),
    [
        ("Don't use any photos, skip any stadium video", "any"),
        ("Keine Bilder, kein Stadionvideo", "photos"),
        ("Only videos except the stadium one", None),
        ("Sadece videolar stadyum olan hariç", None),
    ],
)
async def test_a_row_that_quotes_two_skips_whole_is_said(monkeypatch, message, label) -> None:
    """Failure modes 40 to 42."""
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": message})
    _assert_said(chat, await _say(chat, message, recorded, _row(label, message)), label or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r2", None], ids=["planner-linked", "unlinked"])
@pytest.mark.parametrize(
    ("label", "whole"),
    [(None, True), (None, False), ("photos", False)],
    ids=["no-label-whole", "no-label-half", "photos-half"],
)
@pytest.mark.parametrize(
    ("photos", "videos"),
    [
        ("No photos", "only video except stadium"),
        (ASK, "sadece video stadyum hariç"),
        ("No photos", "only video minus stadium"),
        ("No photos", "only videos stadium"),
        ("No photos", "only video-minus-stadium"),
        (ASK, "sadece videolar stadyumsuz"),
        (ASK, "sadece video kullanma"),
    ],
)
async def test_a_short_tail_behind_only_video_is_said(
    monkeypatch, photos, videos, label, whole, link
) -> None:
    """Failure mode 46."""
    message = f"{photos}, {videos}"
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": message})
    row = _row(label, message if whole else videos, link)
    _assert_said(chat, await _say(chat, message, recorded, row), label or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("whole", [True, False], ids=["whole", "half"])
@pytest.mark.parametrize(
    ("photos", "videos"),
    [
        ("No photos", "only video"),
        ("No photos", "just use videos"),
        (ASK, "sadece videoları kullan"),
        (ASK, "sadece videolar kullanılsın"),
        ("Fotoğraf istemiyorum", "sadece video istiyorum"),
    ],
)
async def test_only_videos_with_nothing_behind_it_is_silent(
    monkeypatch, photos, videos, whole
) -> None:
    """Failure mode 46, the other way round."""
    message = f"{photos}, {videos}"
    chat = _chat(monkeypatch)
    recorded = _extracted({**RECORDED, "description": message})
    row = _row(None, message if whole else videos)
    _assert_planned_without_photos(chat, await _say(chat, message, recorded, row))


@pytest.mark.asyncio
@pytest.mark.parametrize(("label", "link"), [(None, None), ("photo", "r5")])
async def test_a_row_with_no_quote_that_is_not_the_photos_is_said(monkeypatch, label, link) -> None:
    """Failure mode 43."""
    wall = {"id": "r5", "kind": "select", "description": WALL}
    chat = _chat(monkeypatch, STANDS, wall)
    _assert_named(chat, await _say(chat, ASK, _extracted(), _row(label, "", link)), has_name=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r4", None], ids=["planner-linked", "unlinked"])
async def test_the_saved_words_of_an_older_ask_are_enough(monkeypatch, link) -> None:
    """Failure mode 44."""
    ask = "Keine Bilder verwenden"
    chat = _chat(monkeypatch, {**STANDS, "description": ask})
    reply = await _say(chat, REMAKE, _extracted(fresh=True), _row("photos", ask, link))
    _assert_planned_without_photos(chat, reply)


@pytest.mark.asyncio
async def test_the_creators_words_are_said_back_not_the_planners(monkeypatch) -> None:
    """Failure mode 45."""
    chat = _chat(monkeypatch)
    row = _row("blurry shot", BLURRY)
    message = f"{ASK}, {BLURRY}"
    reply = await _say(chat, message, _extracted(RECORDED), row, {**row, "intent_id": "i2"})
    _assert_named(chat, reply)
    assert reply.content.count(f"“{BLURRY}”") == 1, reply.content
