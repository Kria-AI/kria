"""KRI-1752: from the camera pick on the thread to the approved strategy.

Failure list: `docs/reviews/kri-1752-background-pause-failure-modes.md` (rules 17-20, 23, 25).
The chain under test is the real one: the route's state writer, the state reader, the manifest
resolver and the strategy repair.
"""

from __future__ import annotations

import pytest

from app.agents._creator_wire import main_creator_schema
from app.agents._schemas.creator_agent import CreativeStrategy
from app.config import settings
from app.services import creator_capabilities as capabilities
from tests.kria.test_speaker_background_chat import (
    MEDIA,
    POOL_OTHER,
    POOL_VIDEO,
    TAKE,
    _open_gate,
    _strategy,
)

ORIGINAL = POOL_VIDEO
BAKED_1 = "asset-a1111111-1111-4111-8111-111111111111"
BAKED_2 = "asset-b2222222-2222-4222-8222-222222222222"
VIDEOS = [
    *MEDIA,
    *({"media_id": m, "kind": "video", "duration_s": 24.6} for m in (BAKED_1, BAKED_2)),
]


def _gate(monkeypatch, *, pause=True):
    _open_gate(monkeypatch)
    monkeypatch.setattr(settings, "speaker_background_pause_enabled", pause)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, "speakerBackgroundWindows", "visualVideos"],
    )


CLEAR = (None, False)


def _states(*picks: tuple[str | None, bool]) -> dict:
    """The thread state after the app states ``(media_id, take_synced)`` one after another."""
    state: dict = {}
    for media_id, take_synced in picks:
        state = capabilities.state_speaker_background(
            state, media_id=media_id, kind="video", take_synced=take_synced
        )
    return state


def _manifest(state: dict):
    pick = capabilities.camera_background_pick(state)
    return capabilities.resolve_creator_manifest(
        item_id="item-1752",
        edit_format="subtitled",
        media=VIDEOS,
        phone_source_media_ids=[TAKE],
        phone_rendering_allowed=True,
        speaker_background_pick=pick.media_id if pick else None,
        speaker_background_pick_take_synced=bool(pick and pick.take_synced),
        speaker_background_superseded=pick.superseded if pick else (),
    )


def _repaired(state: dict, strategy: CreativeStrategy):
    kept, notices = capabilities.repair_creator_speaker_background(_manifest(state), strategy)
    assert notices == []
    return kept.background_media


def _named(media_id: str, **extra) -> CreativeStrategy:
    return _strategy(background_media={"media_id": media_id, **extra})


def test_a_take_synced_pick_is_marked_on_the_strategy(monkeypatch):
    _gate(monkeypatch)
    kept = _repaired(_states((BAKED_1, True)), _strategy())

    assert (kept.media_id, kept.take_synced, kept.source_start_s) == (BAKED_1, True, 0.0)
    assert kept.model_dump(mode="json") == {"media_id": BAKED_1, "take_synced": True}


@pytest.mark.parametrize("earlier", [ORIGINAL, BAKED_1])
def test_a_retake_replaces_the_file_an_earlier_strategy_still_names(monkeypatch, earlier):
    _gate(monkeypatch)
    state = _states((ORIGINAL, False), (BAKED_1, True), (BAKED_2, True))

    kept = _repaired(state, _named(earlier, take_synced=True))

    assert (kept.media_id, kept.take_synced) == (BAKED_2, True)


def test_an_unpaused_take_after_a_baked_one_goes_back_to_the_original(monkeypatch):
    _gate(monkeypatch)
    state = _states((ORIGINAL, False), (BAKED_1, True), (ORIGINAL, False))

    kept = _repaired(state, _named(BAKED_1, take_synced=True))

    assert (kept.media_id, kept.take_synced) == (ORIGINAL, False)


def test_clearing_between_takes_does_not_bring_a_replaced_file_back(monkeypatch):
    _gate(monkeypatch)
    state = _states((ORIGINAL, False), (BAKED_1, True), CLEAR, (ORIGINAL, False))

    kept = _repaired(state, _named(BAKED_1, take_synced=True))

    assert (kept.media_id, kept.take_synced) == (ORIGINAL, False)


def test_a_cleared_baked_file_is_not_rendered_from_an_earlier_strategy(monkeypatch):
    _gate(monkeypatch)
    state = _states((ORIGINAL, False), (BAKED_1, True), CLEAR)

    assert capabilities.speaker_background_pick_from_state(state) is None
    assert _repaired(state, _named(BAKED_1, take_synced=True)) is None
    # The video the creator uploaded is still theirs to name after a clear.
    assert _repaired(state, _named(ORIGINAL)).media_id == ORIGINAL


def test_clearing_an_ordinary_pick_remembers_nothing(monkeypatch):
    assert _states((ORIGINAL, False), CLEAR) == {}


def test_a_replaced_file_inside_a_sequence_reads_as_the_current_pick(monkeypatch):
    _gate(monkeypatch)
    state = _states((ORIGINAL, False), (BAKED_1, True))
    strategy = _named(ORIGINAL, sequence=[{"media_id": ORIGINAL}, {"media_id": POOL_OTHER}])

    kept = _repaired(state, strategy)

    assert [entry.media_id for entry in kept.sequence] == [BAKED_1, POOL_OTHER]


def test_another_picture_chosen_in_chat_still_wins_and_is_not_marked(monkeypatch):
    _gate(monkeypatch)
    kept = _repaired(_states((BAKED_1, True)), _named(POOL_OTHER, take_synced=True))

    assert (kept.media_id, kept.take_synced) == (POOL_OTHER, False)


@pytest.mark.parametrize("pause", [True, False])
def test_the_model_cannot_mark_a_background_itself(monkeypatch, pause):
    _gate(monkeypatch, pause=pause)
    kept = _repaired(_states((ORIGINAL, False)), _named(ORIGINAL, take_synced=True))

    assert kept.take_synced is False
    assert "take_synced" not in kept.model_dump(mode="json")


def test_a_closed_gate_leaves_the_manifest_as_if_nothing_was_marked(monkeypatch):
    _gate(monkeypatch, pause=False)

    marked = _manifest(_states((BAKED_1, True)))
    unmarked = _manifest(_states((BAKED_1, False)))

    assert marked.model_dump_json() == unmarked.model_dump_json()
    assert _repaired(_states((BAKED_1, True)), _strategy()).take_synced is False


def test_an_ordinary_pick_stores_and_hashes_as_before(monkeypatch):
    _gate(monkeypatch)
    state = _states((ORIGINAL, False), (POOL_OTHER, False))

    assert state == {"speaker_background": {"media_id": POOL_OTHER, "kind": "video"}}
    dumped = _manifest(state).model_dump(mode="json")
    assert not {"speaker_background_pick_take_synced", "speaker_background_superseded"} & set(
        dumped
    )


def test_the_model_schema_never_mentions_the_mark():
    assert "take_synced" not in str(main_creator_schema())
