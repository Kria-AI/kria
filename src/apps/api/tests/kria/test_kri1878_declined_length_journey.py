"""KRI-1878 failure mode 8: the real draft turn names a length the route declines once.

`test_kri1878_declined_length_once.py` proves the card over the route scorecard, which copies
the draft turn's steps. This drives the draft turn itself (``submit_turn`` + ``run_kria_turn``
over scratch Postgres, approval readiness on, the production flag snapshot) on the lip-sync
route of KRI-983 (`test_kri983_lipsync_song_journey.py`, its recorded provider transport), with
the creator also asking "keep it 30 seconds". The song decides a lip-sync video's length, so the
card says once that it can't be 30 seconds, and the draft reply and the approval card never
also list the length under "Have a look at these in the video".

Found by this test, not by the scorecard (which does not run approval readiness): readiness held
that draft ("I can't make this yet: keep it 30 seconds: I can't confirm this draft does it yet",
then "make it without these?"), so in production the creator never reached the card at all. A
route limit is approvable with its line on the card (KRI-983 `declined`), never a hold that
offers to drop the ask; the approve-time re-check must agree.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

from app.config import settings
from app.database import engine as async_engine
from app.main import app
from tests._prod_profile import apply_prod_profile
from tests.kria.test_kri983_lipsync_song_journey import (
    CASE,
    Chat,
    _approve_over_http,
    _propose,
    _seed,
    _wire,
)

LENGTH = "keep it 30 seconds"
LENGTH_UPDATE = {
    "operation": "add",
    "kind": "timing",
    "scope": "global",
    "literal": None,
    "description": LENGTH,
    "facts": {"duration_s": 30},
}
TURN = _propose(song_sync="lipsync", updates=[CASE["brief_update"], LENGTH_UPDATE])
DECLINE = {
    "en": "I can't make this video the length you asked for yet: its length follows your song",
    "tr": "Bu videoyu henüz istediğin uzunlukta yapamıyorum: uzunluğu şarkını takip ediyor",
}


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> None:
    apply_prod_profile(monkeypatch)
    monkeypatch.setattr(settings, "kria_brief_binding_enabled", True)
    monkeypatch.setattr(settings, "ios_device_only_mode", False)
    monkeypatch.setattr(settings, "cloud_render_execution_enabled", True)
    monkeypatch.setattr(settings, "kria_approval_readiness_enabled", True)
    monkeypatch.setattr(settings, "kria_choice_questions_enabled", True)
    monkeypatch.setattr(settings, "user_song_montage_enabled", True)
    monkeypatch.setattr(settings, "song_alignment_turn_deadline_s", 0.0)
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest_asyncio.fixture(autouse=True)
async def _dispose_async_engine():
    yield
    await async_engine.dispose()


@pytest.mark.parametrize("lang", ["en", "tr"])
async def test_the_draft_and_its_approval_card_name_the_declined_length_once(
    monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    from app.database import sync_session
    from app.models import CreationThread

    user_id, thread_id = _seed()
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id)
        thread.state = {**thread.state, "reply_language": lang}
        db.commit()
    chat = Chat(user_id, thread_id, _wire(monkeypatch))
    reply = await chat.send(f"{CASE['message']}, {LENGTH}", TURN)
    approval = chat.approval()

    assert approval is not None, reply.content
    assert chat.verdicts()["r2"] == ("declined", DECLINE[lang])
    assert (reply.payload or {}).get("choice_question") is None
    for text in (reply.content, approval.consequence_summary):
        assert text.count(DECLINE[lang]) == 1, text
        assert LENGTH not in text, text
    approved = await _approve_over_http(chat, monkeypatch)
    assert (approved.status_code, approved.json()["status"]) == (200, "approved"), approved.text
