"""KRI-1936: "fotoğraf kullanma" (no photos) holds through a remake, and asks nothing.

Production thread f6398380 (Montage, four videos and two photos in Visuals, TestFlight 2277,
2026-12-27), read with ``scripts/admin.py --prod GET``. The creator asked for a remake, answered
the photo card with "Hicbiri fotoğraf kullanma" (recorded: ``only_media_kind: video``) and was
still asked which clips to leave out for "fotoğraf". Her next "Videoyu baştan yeniden yap" was read
as ``starts_fresh``, which withdrew every saved ask, that one too. The plan said "without photos",
its strategy took all media, and the video held both photos.

Real submit -> worker -> planner -> compiler -> draft commit -> approval -> dispatch -> phone
montage writer on PostgreSQL, in a chat with 11 videos and 10 photos. Only the model answers are
scripted (the brief extractor's through its real parser, which is where a fresh start withdraws the
saved asks), and no photo file is read (`_rebuild`).

Ways this goes wrong, written before the fix:
1. The remake message withdraws "no photos" with everything else, and the photos come back (the
   incident). So does the next remake after it.
2. The ask survives in the brief, but the strategy, the plan card or the render job still holds
   photos.
3. The fix keeps more than that one ask: a fresh start must still withdraw every other one
   (KRI-816: a stale length, title or "use all of them" held the new plan).
4. A fresh start that itself asks for photos ("start over with my photos too", "put the photos on
   top of the videos") is overruled by the older "no photos".
5. "No photos" the creator already took back comes back to life.
6. The clip planner's own exclusion for "fotoğraf" matches no clip, so Kria asks which clips to
   leave out although the recorded ask already does it (the incident), with the link the planner
   model declares and without it.
7. The fix for 6 swallows another skip: "the blurry shot" matched nothing and must still ask, also
   while "no photos" stands, and "fotoğraf" with no recorded ask must ask as before.
8. Two skips point at the one ask, so one of them may be something else: ask, never guess.
Found by playing the chat after the fix for 6, written before theirs:
9. The draft says "I couldn't tell which clips you asked me to leave out" about the photos it did
   leave out.
10. "Make a montage of these videos" (recorded as "use all of them") counts the ruled-out photos as
   left-out clips and holds the plan behind a "simpler version?" question. A video that is really
   left out must still be counted.
11. A fresh start worded "from these videos", which is recorded as "use all of them", lifts "no
   photos" although it says nothing about photos.
12. "No photos" said again with the fresh start is live twice, so the photo skip matches two asks
   and the question comes back. Also when it is live twice for another reason.
Found by an independent review of that fix, written before theirs:
13. "Start over, show everything" (also recorded as "use all of them") reads a plain "Done" while
   the photos are left out.
14. A fresh start that says how long the photos show is overruled by the older "no photos".
15. The prompt still tells the model that a fresh start withdraws everything, so "start over, and
   forget the no-photos thing" comes back with no removal and "no photos" stands.
16. The clip matcher finds photos for "fotoğraf", but not surely enough: Kria asks which of them to
   leave out although all of them are.
17. The planner declares the "no photos" ask for a skip whose words stand in another ask, and that
   skip disappears without a question.
Asked in review of the plan (#prs, 2026-12-27), written before its test:
18. The approval text and the pinned strategy say "no photos", but the worker reads the project's
   Visuals itself, and the edit it builds for the phone still holds them.
Found by a second independent review, written before theirs:
19. "Start over, keep the beach photo for 3 seconds" names one photo (a row scoped to it, with no
   photo word in its facts), and the older "no photos" still takes it out. Leaving one photo out
   is no wish for the others.
20. As 17, but the planner's words stand in no saved ask at all ("bulanık çekim" for "bulanık olan
   çekimi çıkar"), so nothing shows that the skip is another one's, and it disappears.
21. A fresh start that changes an older ask about something else ("make it 20 seconds") completes
   it with the photo length saved there before "no photos", and that brings the photos back.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app.agents._model_client import ModelInvocation
from app.agents._schemas.brief_extractor import BriefExtractionInput
from app.agents.brief_extractor import BriefExtractorAgent
from app.agents.main_creator import NO_PHOTOS_STANDS_SECTION
from app.config import settings
from app.database import sync_session
from app.kria import planner
from app.kria.brief import BriefRequirement, CreativeBrief
from app.kria.brief_checks import PlanFacts, build_receipts
from app.kria.select_asks import only_video_ask
from app.kria.turn_visuals import turn_visuals
from app.models import (
    CreationThread,
    CreativeBriefVersion,
    CreatorAgentSession,
    CreatorEditDraft,
    Job,
    PlanItemAsset,
)
from app.services import phone_visuals
from app.services.client_protocol import bind_sending_build, unbind_sending_build
from app.services.device_render import device_status
from app.services.phone_sources import PhoneVisualBinding
from app.tasks import generative_build
from tests.kria.test_editor_state_turns_postgres import _seed_job
from tests.kria.test_kri945_global_text_journey import (  # noqa: F401
    _ASKED_INTENT,
    _CLIP_LINE,
    CASE,
    Chat,
    _dismiss_card,
    _dispose_async_engine,  # autouse
    _flags,  # autouse: the production profile
    _Models,
    _propose,
    _seed,
    _wire,
)
from tests.kria.test_kri1736_first_render_title_ask_e2e_postgres import _approve_and_dispatch

PHONE = 53
NO_PHOTOS = "Hicbiri fotoğraf kullanma"
REMAKE = "Videoyu baştan yeniden yap"
AGAIN = "Videoyu bastan yeniden yap"

# The brief as production held it when she answered the photo card (v5, r1-r5).
SAVED = [
    {"id": "r1", "kind": "style", "description": "Bir montaj yap."},
    {"id": "r2", "kind": "select", "description": "Bu videolardan bir montaj yap."},
    {"id": "r3", "kind": "timing", "description": "Video süresi 30 saniye"},
]
SAVED_FACTS = {"r1": {"edit_format": "montage"}, "r2": {"all": True}, "r3": {"duration_s": 30}}
NO_PHOTOS_ROW = {
    "kind": "select",
    "scope": "global",
    "description": "fotoğraf kullanma",
    "facts": {"only_media_kind": "video"},
}
NO_PHOTOS_ASK = {"operation": "add", **NO_PHOTOS_ROW}


def _extracted(*updates: dict[str, Any], fresh: bool = False) -> dict[str, Any]:
    return {
        "brief_updates": list(updates),
        "delegates_all_choices": False,
        "starts_fresh": fresh,
        "request_scope": "rebuild",
        "clarification": None,
    }


def _skip(attribute: str, *, link: str | None = None, intent_id: str = "i1") -> dict[str, Any]:
    return {
        "intent_id": intent_id,
        "op": "exclude",
        "attribute": attribute,
        "source_quote": attribute,
        "requirement_id": link,
    }


def _chat(monkeypatch: pytest.MonkeyPatch, *extra: dict[str, Any], has_video: bool = True) -> Chat:
    """A Turkish Montage with a finished video, photos in Visuals and its brief on."""
    monkeypatch.setattr(settings, "kria_editor_state_turns_enabled", True)
    monkeypatch.setattr("app.tasks.kria_runtime.extract_kria_brief.apply_async", lambda **_: None)
    user_id, thread_id = _seed()
    models = _wire(monkeypatch)
    models.extractor_prompts, models.matched_photos = [], 0
    answer = _Models.invoke

    def invoke(self, *, model: str, prompt: str, **kwargs: Any):  # noqa: ANN202
        if prompt.startswith("You extract newly stated requirements"):
            self.calls["brief_extractor"] += 1
            self.extractor_prompts.append(prompt)
            return ModelInvocation(raw_text=json.dumps(self.turn["brief_extractor"]))
        if self.matched_photos and "You resolve a creator's open-vocabulary request" in prompt:
            photos = [alias for alias, kind, _ in _CLIP_LINE.findall(prompt) if kind != "video"]
            rows = [
                {"media": alias, "confidence": 0.84, "evidence": "a still photo"}
                for alias in photos[: self.matched_photos]
            ]
            asked = _ASKED_INTENT.findall(prompt)
            found = [{"intent_id": intent_id, "assignments": rows} for intent_id in asked]
            self.calls["photos_matched"] += len(rows)
            return ModelInvocation(raw_text=json.dumps({"intents": found}))
        if prompt.startswith("CREATION TEXT COMPOSITION"):  # the worker's: leave the text as it is
            as_planned = {
                "intent": "describe",
                "confidence": 0.9,
                "reply": "As planned.",
                "ops": [],
            }
            return ModelInvocation(raw_text=json.dumps(as_planned))
        return answer(self, model=model, prompt=prompt, **kwargs)

    monkeypatch.setattr(_Models, "invoke", invoke)
    rows = [
        BriefRequirement(**{"scope": "global", "facts": SAVED_FACTS.get(row["id"], {}), **row})
        for row in (*SAVED, *extra)
    ]
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id, with_for_update=True)
        thread.state = {**(thread.state or {}), "reply_language": "tr"}
        session_id = thread.active_creator_agent_session_id
        db.add(
            CreativeBriefVersion(
                thread_id=thread_id,
                version=1,
                requirements=[row.model_dump(mode="json") for row in rows],
            )
        )
        db.commit()
    if has_video:
        job_id = _seed_job(user_id, session_id)
        with sync_session() as db:
            db.get(CreationThread, thread_id, with_for_update=True).active_job_id = job_id
            assert db.get(CreatorAgentSession, session_id).target_job_id == job_id
            db.commit()
    return Chat(user_id, thread_id, models)


async def _say(  # noqa: ANN202
    chat: Chat,
    message: str,
    extracted: dict[str, Any],
    *skips: dict[str, Any],
    found: list[dict[str, Any]] | None = None,
):
    """One message as the phone sends it. The Main Creator takes all media, as production's did.

    ``found``: the clips the matcher finds for a skip; none unless a test says so.
    """
    if chat.turn_ids:
        await _dismiss_card(chat)
    token = bind_sending_build(PHONE)
    try:
        return await chat.send(
            message,
            {
                "brief_extractor": extracted,
                "main_creator": _propose(intents=[], opening_title=None),
                "clip_intent_planner": list(skips),
                "resolver": found or [],
            },
        )
    finally:
        unbind_sending_build(token)


def _photos(chat: Chat) -> set[str]:
    with sync_session() as db:
        item_id = db.get(CreationThread, chat.thread_id).active_plan_item_id
        ids = db.scalars(
            select(PlanItemAsset.id).where(
                PlanItemAsset.plan_item_id == item_id, PlanItemAsset.kind == "image"
            )
        )
        return {f"asset-{asset_id}" for asset_id in ids}


def _in_edit(chat: Chat, strategy: dict[str, Any]) -> set[str]:
    """The photos every reader (card, budget, gate, worker) counts as part of this edit."""
    return set(
        turn_visuals(
            ((photo, "image") for photo in _photos(chat)), strategy=strategy, brief=chat.brief()
        )
    )


async def _rebuild(monkeypatch: pytest.MonkeyPatch, chat: Chat) -> SimpleNamespace:
    """Tap the plan card, then let the real worker build the edit the phone is handed.

    ``photos`` / ``videos``: what its timeline holds. ``recipe``: the phone's own drawing orders.
    The one seam is reading a photo's bytes from storage to hash them.
    """
    token = bind_sending_build(PHONE)
    try:
        dispatched = await _approve_and_dispatch(chat)
    finally:
        unbind_sending_build(token)

    def bind(_open, *, job_id, story_timeline, kinds):  # noqa: ANN001, ANN202
        rows = {row.media_id: row for row in story_timeline if row.lane == "asset"}
        return tuple(
            PhoneVisualBinding(
                media_id=media_id,
                gcs_path=row.gcs_path,
                generation=row.generation,
                sha256="b" * 64,
                byte_count=2048,
                kind=row.kind,
            )
            for media_id, row in rows.items()
        )

    monkeypatch.setattr(phone_visuals, "bind_phone_visuals", bind)
    await asyncio.to_thread(generative_build._run_generative_job, str(dispatched.id))
    with sync_session() as db:
        job = db.get(Job, dispatched.id)
        assert job.status == "awaiting_device", (job.failure_reason, job.error_detail)
        (variant,) = job.assembly_plan["variants"]
        request = device_status(job, variant["variant_id"]).request
        timeline = variant["story_timeline"]
        return SimpleNamespace(
            strategy=job.all_candidates["creator_strategy"],
            photos={f"asset-{row['media_id']}" for row in timeline if row["kind"] == "image"},
            videos={row["media_id"] for row in timeline if row["kind"] == "video"},
            recipe=json.dumps(request.recipe.model_dump(mode="json")),
        )


def _photos_drawn(chat: Chat, built: SimpleNamespace) -> set[str]:
    return {photo for photo in _photos(chat) if photo.removeprefix("asset-") in built.recipe}


def _live(chat: Chat) -> list:
    return chat.brief().live()


def _draft_text(chat: Chat) -> str:
    with sync_session() as db:
        draft = db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.thread_id == chat.thread_id, CreatorEditDraft.is_head.is_(True)
            )
        )
        document = draft.snapshot_json
    return json.dumps(
        {key: document.get(key) for key in ("strategy", "review", "plan_card", "contract")}
    )


def _assert_planned_without_photos(chat: Chat, reply) -> None:  # noqa: ANN001
    assert reply.event_type == "draft_applied", reply.content
    assert planner._unapplied_exclusion_notice() not in reply.content
    assert "çıkarmamı istediğini anlayamadım" not in reply.content, reply.content
    assert "Bütün fotoğrafları çıkardım" not in reply.content, reply.content
    assert not _in_edit(chat, chat.strategy), "photos are in the edit"
    picked = chat.strategy["selected_media_ids"]
    assert chat.strategy["media_scope"] == "selected" and picked, chat.strategy
    assert not [media_id for media_id in picked if media_id.startswith("asset-")]
    held = _draft_text(chat)
    assert not [photo for photo in _photos(chat) if photo in held], "the draft names a photo"


def _assert_asked_what_to_leave_out(chat: Chat, reply, *labels: str) -> None:  # noqa: ANN001
    assert reply.event_type == "assistant_response", reply.content
    question = (reply.payload or {}).get("clip_question") or {}
    assert [row["op"] for row in question.get("categories", [])] == ["exclude"] * len(labels)
    assert [row["label"] for row in question["categories"]] == list(labels)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["r4", None], ids=["planner-linked", "same-words"])
async def test_the_production_chat(monkeypatch, link) -> None:
    """Failure modes 1, 2, 6 and 18: events of 2026-12-27 10:56 to 11:08, her tap, the edit."""
    chat = _chat(monkeypatch)
    _assert_planned_without_photos(
        chat, await _say(chat, NO_PHOTOS, _extracted(NO_PHOTOS_ASK), _skip("fotoğraf", link=link))
    )
    # The clip planner reads the kept ask again: with its skip and without.
    for message, skips in ((REMAKE, [_skip("fotoğraf", link=link)]), (AGAIN, [])):
        reply = await _say(chat, message, _extracted(fresh=True), *skips)
        assert NO_PHOTOS_STANDS_SECTION in chat.models.extractor_prompts[-1]
        _assert_planned_without_photos(chat, reply)
        # Failure mode 3: nothing else outlives the fresh start.
        assert [only_video_ask(req) for req in _live(chat)] == [True], _live(chat)

    built = await _rebuild(monkeypatch, chat)
    pinned = built.strategy
    assert not _in_edit(chat, pinned)
    assert not [media_id for media_id in pinned["selected_media_ids"] if "asset-" in media_id]
    assert (built.photos, _photos_drawn(chat, built)) == (set(), set())
    assert len(built.videos) == 11


@pytest.mark.asyncio
async def test_without_the_ask_the_rebuilt_edit_holds_every_photo(monkeypatch) -> None:
    """Control for failure mode 18: the same remake, with nothing said against photos."""
    chat = _chat(monkeypatch)
    reply = await _say(chat, REMAKE, _extracted(fresh=True))
    assert reply.event_type == "draft_applied", reply.content
    built = await _rebuild(monkeypatch, chat)
    assert len(_photos(chat)) == 10
    assert built.photos == _photos_drawn(chat, built) == _photos(chat)


@pytest.mark.asyncio
async def test_a_remake_alone_keeps_the_recorded_ask(monkeypatch) -> None:
    """Failure modes 1 and 3 with no question in the way."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"})
    _assert_planned_without_photos(chat, await _say(chat, REMAKE, _extracted(fresh=True)))
    assert [req.id for req in _live(chat)] == ["r4"]


FRESH_WITH_PHOTOS = {
    "photos-too": {"kind": "select", "facts": {"include_media_kind": "photo"}},
    "photos-on-top": {"kind": "style", "facts": {"photo_placement": "overlay"}},
    "each-photo-so-long": {"kind": "timing", "scope": "per_clip", "facts": {"photo_hold_s": 0.6}},
    "photos-on-top-so-long": {"kind": "timing", "facts": {"photo_overlay_hold_s": 0.6}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", FRESH_WITH_PHOTOS.values(), ids=FRESH_WITH_PHOTOS)
async def test_a_fresh_start_that_asks_for_photos_gets_them(monkeypatch, ask) -> None:
    """Failure modes 4 and 14."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"})
    said = {"operation": "add", "scope": "global", "description": "fotoğraflarım da olsun", **ask}
    reply = await _say(chat, "Baştan başla, fotoğraflarım da olsun", _extracted(said, fresh=True))
    assert reply.event_type == "draft_applied", reply.content
    assert not any(only_video_ask(req) for req in _live(chat)), _live(chat)
    assert _in_edit(chat, chat.strategy) == _photos(chat)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["timing", "text", "select"])
async def test_a_fresh_start_that_names_one_photo(monkeypatch, kind) -> None:
    """Failure mode 19: its stay or its text needs the photo; leaving it out needs none."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"})
    said = {
        "timing": {"description": "sahil fotoğrafı 3 saniye", "facts": {"duration_s": 3}},
        "text": {"literal": "Sahil"},
        "select": {"description": "sahil fotoğrafını çıkar"},
    }[kind]
    scope = f"clip:{min(_photos(chat))}"
    ask = {"operation": "add", "kind": kind, "scope": scope, **said}
    await _say(chat, "Baştan başla, sahil fotoğrafı 3 saniye kalsın", _extracted(ask, fresh=True))
    kept = any(only_video_ask(req) for req in _live(chat))
    assert kept is (kind == "select"), _live(chat)


@pytest.mark.asyncio
async def test_a_photo_named_with_the_fresh_start_is_in_the_rebuilt_edit(monkeypatch) -> None:
    """Failure mode 19 on the edit the phone is handed."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"})
    named = min(_photos(chat))
    ask = {
        "operation": "add",
        "kind": "timing",
        "scope": f"clip:{named}",
        "description": "sahil fotoğrafı 3 saniye",
        "facts": {"photo_hold_s": 3.0},
    }
    words = "Baştan başla, sahil fotoğrafı 3 saniye kalsın"
    reply = await _say(chat, words, _extracted(ask, fresh=True))
    assert reply.event_type == "draft_applied", reply.content
    built = await _rebuild(monkeypatch, chat)
    assert named in built.photos and named in _photos_drawn(chat, built)
    assert len(built.videos) == 11


@pytest.mark.asyncio
async def test_an_older_photo_length_brings_no_photos_back(monkeypatch) -> None:
    """Failure mode 21."""
    paced = {"id": "r4", "kind": "timing", "description": "fotoğraflar kısa kalsın"}
    chat = _chat(
        monkeypatch, {**paced, "facts": {"photo_hold_s": 0.6}}, {**NO_PHOTOS_ROW, "id": "r5"}
    )
    longer = {"operation": "change", "target_requirement_id": "r4", "expected_version": 1}
    longer |= {"facts": {"duration_s": 20}}
    await _say(chat, "Baştan başla, 20 saniye olsun", _extracted(longer, fresh=True))
    assert any(only_video_ask(req) for req in _live(chat)), _live(chat)
    assert not _in_edit(chat, chat.strategy)


@pytest.mark.asyncio
async def test_a_fresh_start_from_these_videos_brings_no_photos_back(monkeypatch) -> None:
    """Failure mode 11: production recorded "make a montage from these videos" as "use all"."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"})
    words = "Bu videolardan baştan bir montaj yap"
    every = {"operation": "add", "kind": "select", "scope": "global", "description": words}
    reply = await _say(chat, words, _extracted({**every, "facts": {"all": True}}, fresh=True))
    _assert_planned_without_photos(chat, reply)


@pytest.mark.asyncio
async def test_no_photos_said_again_with_the_fresh_start_stands_once(monkeypatch) -> None:
    """Failure mode 12."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"})
    reply = await _say(
        chat,
        "Baştan yap, fotoğraf kullanma",
        _extracted(NO_PHOTOS_ASK, fresh=True),
        _skip("fotoğraf"),
    )
    _assert_planned_without_photos(chat, reply)
    assert [only_video_ask(req) for req in _live(chat)] == [True], _live(chat)


@pytest.mark.asyncio
async def test_no_photos_said_twice_is_still_one_ask(monkeypatch) -> None:
    """Failure mode 12."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"}, {**NO_PHOTOS_ROW, "id": "r5"})
    reply = await _say(chat, NO_PHOTOS, _extracted(), _skip("fotoğraf"))
    _assert_planned_without_photos(chat, reply)
    assert sum(only_video_ask(req) for req in _live(chat)) == 2


@pytest.mark.asyncio
async def test_photos_the_matcher_was_unsure_of_are_not_asked_about(monkeypatch) -> None:
    """Failure mode 16."""
    chat = _chat(monkeypatch)
    chat.models.matched_photos = 3
    reply = await _say(chat, NO_PHOTOS, _extracted(NO_PHOTOS_ASK), _skip("fotoğraf", link="r4"))
    assert chat.models.calls["photos_matched"], "the matcher named no photo"
    _assert_planned_without_photos(chat, reply)


@pytest.mark.asyncio
async def test_a_fresh_start_that_lifts_no_photos_brings_them_back(monkeypatch) -> None:
    """Failure mode 15: the model is told, and its removal beside a fresh start counts."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"})
    lifted = {"operation": "remove", "target_requirement_id": "r4", "expected_version": 1}
    words = "Baştan başla, fotoğraf yasağını unut"
    reply = await _say(chat, words, _extracted(lifted, fresh=True))
    assert reply.event_type == "draft_applied", reply.content
    assert NO_PHOTOS_STANDS_SECTION in chat.models.extractor_prompts[-1]
    assert _in_edit(chat, chat.strategy) == _photos(chat)

    await _say(chat, REMAKE, _extracted(fresh=True))
    assert NO_PHOTOS_STANDS_SECTION not in chat.models.extractor_prompts[-1]


@pytest.mark.asyncio
async def test_no_photos_taken_back_stays_taken_back(monkeypatch) -> None:
    """Failure mode 5, and the creator's way out in a message that is no fresh start."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"})
    back = {"operation": "remove", "target_requirement_id": "r4", "expected_version": 1}
    await _say(chat, "Fotoğrafları kullanabilirsin", _extracted(back))
    assert _in_edit(chat, chat.strategy) == _photos(chat)

    await _say(chat, REMAKE, _extracted(fresh=True))
    assert not _live(chat)
    assert _in_edit(chat, chat.strategy) == _photos(chat)
    built = await _rebuild(monkeypatch, chat)
    assert built.photos == _photos_drawn(chat, built) == _photos(chat)
    assert len(built.videos) == 11


@pytest.mark.asyncio
async def test_a_skip_the_ask_does_not_cover_is_still_asked(monkeypatch) -> None:
    """Failure mode 7."""
    blurry = "bulanık çekim"
    chat = _chat(
        monkeypatch,
        {**NO_PHOTOS_ROW, "id": "r4"},
        {"id": "r5", "kind": "select", "description": f"{blurry} olmasın"},
    )
    reply = await _say(chat, f"{blurry} olmasın", _extracted(), _skip(blurry, link="r5"))
    _assert_asked_what_to_leave_out(chat, reply, blurry)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "saved"),
    [
        ("select", "bulanık çekim olmasın"),
        ("select", "bulanık olan çekimi çıkar"),
        ("style", "leave out the blurry shot"),
    ],
)
async def test_a_skip_declared_for_the_wrong_ask_is_still_asked(monkeypatch, kind, saved) -> None:
    """Failure modes 17 and 20."""
    blurry = "bulanık çekim"
    chat = _chat(
        monkeypatch,
        {**NO_PHOTOS_ROW, "id": "r4"},
        {"id": "r5", "kind": kind, "description": saved},
    )
    reply = await _say(chat, f"{blurry} olmasın", _extracted(), _skip(blurry, link="r4"))
    _assert_asked_what_to_leave_out(chat, reply, blurry)


@pytest.mark.asyncio
async def test_the_ask_in_other_words_still_carries_its_own_skip(monkeypatch) -> None:
    """Control for failure mode 20: every other saved ask is typed, so the skip is this one's."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4", "description": "sadece videolar"})
    reply = await _say(chat, "fotoğraf olmasın", _extracted(), _skip("fotoğraf", link="r4"))
    _assert_planned_without_photos(chat, reply)


@pytest.mark.asyncio
async def test_photos_with_no_recorded_ask_are_still_asked(monkeypatch) -> None:
    """Failure mode 7: only the typed ask settles it, never the word."""
    chat = _chat(monkeypatch)
    reply = await _say(chat, NO_PHOTOS, _extracted(), _skip("fotoğraf"))
    _assert_asked_what_to_leave_out(chat, reply, "fotoğraf")


@pytest.mark.asyncio
async def test_two_skips_on_the_one_ask_are_asked(monkeypatch) -> None:
    """Failure mode 8."""
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"})
    reply = await _say(
        chat,
        "fotoğraf ve bulanık çekim olmasın",
        _extracted(),
        _skip("fotoğraf", link="r4"),
        _skip("bulanık çekim", link="r4", intent_id="i2"),
    )
    _assert_asked_what_to_leave_out(chat, reply, "fotoğraf", "bulanık çekim")


@pytest.mark.asyncio
async def test_a_left_out_video_stays_out_beside_no_photos(monkeypatch) -> None:
    """Failure modes 1 and 7 together: the remake leaves out one video too, and nothing else."""
    clip, blurry = CASE["clips"][3], "bulanık çekim"
    chat = _chat(monkeypatch, {**NO_PHOTOS_ROW, "id": "r4"})
    ask = {"kind": "select", "scope": "global", "description": f"{blurry} olmasın"}
    found = {"intent_id": "i1", "evidence": clip["summary"], "subjects": [clip["subject"]]}
    reply = await _say(
        chat,
        f"Baştan yap, {blurry} olmasın",
        _extracted({"operation": "add", **ask}, fresh=True),
        _skip(blurry),
        found=[found],
    )
    assert reply.event_type == "draft_applied", reply.content
    built = await _rebuild(monkeypatch, chat)
    assert (built.photos, _photos_drawn(chat, built)) == (set(), set())
    left_out = f"analysis-proxy-ios-{clip['uuid']}.mp4"
    assert left_out not in built.videos and left_out not in built.recipe
    assert len(built.videos) == 10


def test_a_left_out_video_is_still_counted() -> None:
    """Failure mode 10's other half: only the photos leave the count."""
    everything = BriefRequirement(
        id="r2", kind="select", scope="global", description="all of them", facts={"all": True}
    )
    no_photos = BriefRequirement(**NO_PHOTOS_ROW, id="r4")
    facts = PlanFacts(
        attached_media_count=5,
        unused_media_ids=("clip-3", "asset-1", "asset-2"),
        attached_photo_ids=("asset-1", "asset-2"),
    )
    [receipt] = [
        r for r in build_receipts([everything, no_photos], facts) if r.requirement_id == "r2"
    ]
    assert (receipt.status, receipt.reason) == ("partial", "Left out 1 of your 3 clips")
    [alone] = build_receipts([everything], facts)
    assert alone.reason == "Left out 3 of your 5 clips"

    # Failure mode 13: with every video in, it still says that the photos are not.
    facts = dataclasses.replace(facts, unused_media_ids=("asset-1", "asset-2"))
    [receipt] = [
        r for r in build_receipts([everything, no_photos], facts) if r.requirement_id == "r2"
    ]
    assert receipt.status == "met"
    assert receipt.reason == "All your videos are in. Your photos are left out, as you asked."


def test_the_prompt_is_unchanged_without_a_live_no_photos_ask() -> None:
    """Failure mode 15's other half: every other turn keeps its bytes."""
    row = BriefRequirement(**NO_PHOTOS_ROW, id="r4")

    def prompt(brief: CreativeBrief | None) -> str:
        request = BriefExtractionInput(user_message=REMAKE, current_brief=brief)
        return BriefExtractorAgent(None).render_prompt(request)

    plain = prompt(None)
    taken_back = CreativeBrief(
        version=2, requirements=[row.model_copy(update={"status": "superseded"})]
    )
    assert prompt(CreativeBrief()) == prompt(taken_back) == plain
    assert prompt(CreativeBrief(version=1, requirements=[row])) == (
        f"{plain.rstrip()}\n\n{NO_PHOTOS_STANDS_SECTION}\n"
    )


@pytest.mark.asyncio
async def test_the_main_creator_is_told_when_it_reads_the_brief_itself(monkeypatch) -> None:
    """Failure mode 15 before the first video, when no separate extraction runs."""
    for kept in ([{**NO_PHOTOS_ROW, "id": "r4"}], []):
        chat = _chat(monkeypatch, *kept, has_video=False)
        reads_itself = _propose(intents=[], opening_title=None)
        reads_itself |= {"starts_fresh": True, "brief_updates": []}
        await chat.send(REMAKE, {"main_creator": reads_itself, "clip_intent_planner": []})
        assert not chat.models.extractor_prompts, "a separate extraction ran"
        assert (NO_PHOTOS_STANDS_SECTION in chat.models.main_prompts[-1]) is bool(kept)
        assert _in_edit(chat, chat.strategy) == (set() if kept else _photos(chat))
