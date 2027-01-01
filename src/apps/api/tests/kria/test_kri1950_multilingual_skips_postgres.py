"""KRI-1950 regression cases sharing the dropped photo skip chat and fixtures."""

import pytest

from tests.kria.test_kri945_global_text_journey import (  # noqa: F401
    _dispose_async_engine,
    _flags,
)
from tests.kria.test_kri1936_no_photos_remake_postgres import (
    REMAKE,
    _chat,
    _extracted,
    _say,
)
from tests.kria.test_kri1950_dropped_photo_skip_postgres import (  # noqa: F401
    RECORDED,
    _assert_said,
    _row,
    _saved_in_earlier_turns,
)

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
