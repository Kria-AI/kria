"""Prod threads b44103a6, 88edb12f, b165db1a: "Fast switch between images" is asked "Which photos
go on top of a video?" and every answer was "None" / "Skip".

Failure modes written first (each is a test below). The gate itself is the real
`planner._gate_unresolved_choices`; only the thread's media, brief and strategy are replayed.

* the recorded request asks the card: 6 videos + 10 photos, 6 + 9, 4 + 15, the brief the thread
  held (style rows, none carrying a placement fact) -> no card, on the first turn AND on a later
  turn of the same thread (the count is the manifest's, not a per-turn model field);
* the same request over a videos-led pool (4 videos + 2 photos) still asks: the card has not
  vanished, only the case the photos are the story (negative control: same request, other media);
* the creator's own wording needs no server guess: Turkish and English requests give one answer
  for one pool, because the gate reads typed fields and never the words (KRI-667);
* the model's fact still decides: a global `sequence` or `overlay` fact, or one photo's own fact,
  asks nothing on a videos-led pool;
* edges of the count: 1 video + 1 photo asks (a card has its video), 1 video + 15 photos does
  not, 3 videos + 3 photos asks (the pinned positive), 0 videos asks nothing;
* the teaching: where photo placement is taught, the Main Creator and the brief extractor prompts
  say that photos that are the cuts ("fast switch between images") are recorded as global
  `sequence`; where it is not taught, the prompt is byte-identical to before (the flag-off
  guard `test_photo_placement_teaching_is_only_sent_to_supported_montage_prompts`).

Not provable offline: that the model records the fact for the recorded wording. That needs a paid
live eval, which this change does not run; the prompt text is the only evidence for it.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents._schemas.creator_agent import (
    CapabilityAvailability,
    CreatorMediaRef,
    ResolvedCreatorManifest,
)
from app.config import settings
from app.kria import planner
from app.kria.brief import BriefUpdate, apply_updates
from tests.kria.test_kri775_merope_m2_replay import (
    CREATOR_ID,
    THREAD_ID,
    planned_turn,
    prod_flags,
)

# Media counts read from the three threads' `media_added` events and clip questions.
THREADS = {
    "b44103a6": (6, 10),
    "88edb12f": (6, 9),
    "b165db1a": (4, 15),
}
REQUEST = (
    "Last week I went to fenerbahce away against lask in champions league. Add details from the "
    "match and create a vlog. Fast switch between images I first landed in Salzburg and took "
    "some of these pictures before going to Linz for the game"
)
TURKISH_REQUEST = (
    "Geçen hafta Fenerbahçe'nin LASK deplasmanına gittim. Maçtan detaylar ekle ve bir vlog yap. "
    "Fotoğraflar hızlı geçsin, önce Salzburg'a indim."
)
# The brief b165db1a held when it asked: r1 and r2 are the model's own rows for the request, and
# neither carries a placement fact (r2 is the proof of the gap the teaching closes).
THREAD_BRIEF_ROWS = (
    "create a vlog",
    "Fast switch between images",
)


def _manifest(videos: int, photos: int) -> ResolvedCreatorManifest:
    return ResolvedCreatorManifest(
        item_id="item-1",
        edit_format="montage",
        render_program="guided",
        media=[
            *(
                CreatorMediaRef(media_id=f"analysis-proxy-{i:04d}", kind="video")
                for i in range(videos)
            ),
            *(
                CreatorMediaRef(media_id=f"asset-{i:08x}-photo", kind="image")
                for i in range(photos)
            ),
        ],
        capabilities={"timed_cards": CapabilityAvailability(available=True)},
        context_hash="b" * 64,
        manifest_hash="a" * 64,
    )


def _brief(*rows: BriefUpdate, request: str = REQUEST):
    updates = [
        BriefUpdate(kind="style", scope="global", description=text) for text in THREAD_BRIEF_ROWS
    ]
    return apply_updates(None, [*updates, *rows], source_turn_id="1", creator_text=request)


def _fact(placement: str, scope: str = "global") -> BriefUpdate:
    return BriefUpdate(
        kind="style",
        scope=scope,
        description="Photo placement",
        facts={"photo_placement": placement},
    )


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    prod_flags(monkeypatch)
    monkeypatch.setattr(settings, "kria_choice_questions_enabled", True)
    monkeypatch.setattr(settings, "kria_clip_selection_questions_enabled", True)


def _planned(manifest: ResolvedCreatorManifest):
    render = {
        "strategy": {
            "edit_format": "montage",
            "media_scope": "all",
            "pacing": "fast",
            "direction": "guided_story",
            "archetype": "day_vlog",
            "audio_strategy": "original_audio",
        },
        "draft_reply": "Here is the montage.",
        "media_snapshot": {
            "clip_assignments": [
                {"media_id": m.media_id, "kind": "video", "duration_s": 10.0, "has_audio": True}
                for m in manifest.media
                if m.kind == "video"
            ]
        },
    }
    return replace(planned_turn(render), brief_manifest=manifest)


async def _gate(monkeypatch, manifest, brief, thread):
    monkeypatch.setattr(planner, "load_latest_brief", AsyncMock(return_value=brief))
    monkeypatch.setattr(
        planner, "_load_thread_events", AsyncMock(side_effect=lambda *a, **k: thread)
    )
    return await planner._gate_unresolved_choices(
        SimpleNamespace(), _planned(manifest), thread_id=THREAD_ID, creator_id=CREATOR_ID
    )


def _asked_card(turn) -> bool:
    card = turn.plan.clip_question
    return bool(card and any(c.get("op") == "photo_overlay" for c in card["categories"]))


@pytest.mark.parametrize("thread", list(THREADS))
async def test_the_recorded_request_over_the_recorded_media_asks_no_photo_card(monkeypatch, thread):
    videos, photos = THREADS[thread]
    manifest = _manifest(videos, photos)
    first_turn = [("user", {"text": REQUEST})]
    later_turn = [
        *first_turn,
        ("assistant", {"turn_value": "question"}),
        ("user", {"text": "Update the information on the video to match the content."}),
    ]

    for events in (first_turn, later_turn):
        turn = await _gate(monkeypatch, manifest, _brief(), events)
        assert not _asked_card(turn), (thread, len(events))


async def test_the_same_request_over_a_videos_led_pool_still_asks(monkeypatch):
    turn = await _gate(monkeypatch, _manifest(4, 2), _brief(), [("user", {"text": REQUEST})])

    assert _asked_card(turn)
    [category] = turn.plan.clip_question["categories"]
    assert len(category["candidate_media_ids"]) == 2


@pytest.mark.parametrize("request_text", [REQUEST, TURKISH_REQUEST])
async def test_the_wording_never_moves_the_gate(monkeypatch, request_text):
    brief = _brief(request=request_text)
    pool_led = await _gate(monkeypatch, _manifest(4, 15), brief, [])
    video_led = await _gate(monkeypatch, _manifest(4, 2), brief, [])

    assert not _asked_card(pool_led)
    assert _asked_card(video_led)


@pytest.mark.parametrize(
    "rows",
    [
        (_fact("sequence"),),
        (_fact("overlay"),),
        (_fact("overlay", "clip:asset-00000001-photo"),),
    ],
)
async def test_the_models_placement_fact_still_closes_the_card(monkeypatch, rows):
    turn = await _gate(monkeypatch, _manifest(4, 2), _brief(*rows), [])

    assert not _asked_card(turn)


@pytest.mark.parametrize(
    ("videos", "photos", "asks"),
    [(1, 1, True), (3, 3, True), (4, 2, True), (1, 15, False), (2, 3, False), (0, 3, False)],
)
async def test_the_card_asks_only_while_the_videos_carry_the_edit(
    monkeypatch, videos, photos, asks
):
    turn = await _gate(monkeypatch, _manifest(videos, photos), _brief(), [])

    assert _asked_card(turn) is asks


def test_the_teaching_names_photos_that_are_the_cuts_only_where_placement_is_taught(monkeypatch):
    from app.agents._schemas.brief_extractor import BriefExtractionInput
    from app.agents.brief_extractor import BriefExtractorAgent
    from app.agents.main_creator import MainCreatorAgent, MainCreatorInput, photo_placement_taught
    from tests.services.test_creator_capabilities import (
        _enable_guided,
        _enable_timed_cards,
        _timed_manifest,
    )

    def rendered(manifest):
        main = MainCreatorAgent(None).render_prompt(
            MainCreatorInput(
                user_message="Make this edit.", capability_manifest=manifest, brief_enabled=True
            )
        )
        narrow = BriefExtractorAgent(None).render_prompt(
            BriefExtractionInput(
                user_message="Change the photos.",
                require_request_scope=True,
                photo_placement_open=photo_placement_taught(manifest),
            )
        )
        return main, narrow

    _enable_guided(monkeypatch)
    _enable_timed_cards(monkeypatch)
    for prompt in rendered(_timed_manifest(monkeypatch)):
        assert "fast switch between images" in prompt
        assert "so the creator is never asked where the photos go" in " ".join(prompt.split())

    monkeypatch.setattr("app.config.settings.phone_timed_cards_enabled", False)
    for prompt in rendered(_timed_manifest(monkeypatch)):
        assert "fast switch between images" not in prompt
