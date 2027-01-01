"""KRI-1950 regression cases sharing the dropped photo skip chat and fixtures."""

import pytest

from tests.kria.test_kri945_global_text_journey import (  # noqa: F401
    _dispose_async_engine,
    _flags,
)
from tests.kria.test_kri1936_no_photos_remake_postgres import (
    _chat,
    _extracted,
    _say,
)
from tests.kria.test_kri1950_dropped_photo_skip_postgres import (  # noqa: F401
    ASK,
    RECORDED,
    _assert_said,
    _row,
    _saved_in_earlier_turns,
)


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
