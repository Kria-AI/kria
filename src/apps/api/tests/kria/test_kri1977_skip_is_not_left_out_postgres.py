"""KRI-1977: a clip the creator asked to leave out is not a clip Kria left out.

Production chat "Deneme Video Montajı" (Montage, three videos and two photos, a finished video,
TestFlight 2294, 2026-12-30 about 19:42 UTC). The first message was "Bu video ve fotoğraflardan
kısa bir montaj yap" (recorded as "use all of them"). "Hayvanların olduğu videoyu kullanma" then
made nothing: "Bu video ve fotoğrafları kullan: 5 klibinden 1 tanesi dışarıda kaldı", with the offer
of a simpler version that leaves out "use these videos and photos". After "Evet, böyle hazırla" the
right video was gone, and a card said "Partly done" about an ask that was carried out.

The chat runs as in ``test_kri1936_no_photos_remake_postgres`` (real submit -> worker -> planner ->
compiler -> draft commit -> approval -> dispatch -> phone montage writer on PostgreSQL, with 11
videos and 10 photos); only the model answers are scripted.

Ways this goes wrong, written before the fix:
1. The one clip the creator just asked to leave out is counted against "use all of them", and the
   plan is held behind a question (the incident): with the link the clip planner declares, by the
   words the two share, and when the skip was never saved as an ask of its own.
2. The plan asks nothing, but keeps the clip, or leaves out more than that clip.
3. A clip that is missing for another reason is no longer reported.
4. The ask reads a bare "Done", so nobody is told that a clip is out.
5. "Use all the clips after all", said after the skip, is overruled in silence when the clip
   planner reads the old skip again.
6. "Use all of these, but not the dark one" in one message counts the dark one as left out.
7. The finished video's review still says "Partly", because it counts on its own.
8. "No photos" and a skip together: each takes only its own out of the count, and the sentence about
   the photos hides that a video is out too.
9. A skip that could not be applied (its clip still plays) is said to be out.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.database import sync_session
from app.kria.brief import BriefRequirement, CreativeBrief
from app.kria.brief_checks import PlanFacts, _draft_media_use, build_receipts
from app.kria.select_asks import skipped_clip_ids
from app.models import Job
from app.tasks.kria_runtime import _montage_media_use
from tests.kria.test_kri945_global_text_journey import (  # noqa: F401
    CASE,
    _dispose_async_engine,  # autouse
    _flags,  # autouse: the production profile
)
from tests.kria.test_kri1936_no_photos_remake_postgres import (
    NO_PHOTOS_ROW,
    _chat,
    _extracted,
    _photos,
    _rebuild,
    _say,
    _skip,
)

SKIP = "Hayvanların olduğu videoyu kullanma"
ANIMALS = "Hayvanların olduğu videoyu"
SKIP_ROW = {"kind": "select", "scope": "global", "description": SKIP}
ALL_ROW = {
    "kind": "select",
    "scope": "global",
    "description": "Bu video ve fotoğrafları kullan",
    "facts": {"all": True},
}
CLIP = CASE["clips"][3]
SKIPPED = f"analysis-proxy-ios-{CLIP['uuid']}.mp4"
FOUND = [{"intent_id": "i1", "evidence": CLIP["summary"], "subjects": [CLIP["subject"]]}]


# -- the chat ---------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved", "link"),
    [(True, "r4"), (True, None), (False, None)],
    ids=["planner-linked", "same-words", "never-saved"],
)
async def test_the_production_chat(monkeypatch, saved, link) -> None:
    """Failure modes 1, 2, 4 and 7: the message, the tap on the plan, the edit, its review."""
    chat = _chat(monkeypatch)
    updates = [{"operation": "add", **SKIP_ROW}] if saved else []
    reply = await _say(chat, SKIP, _extracted(*updates), _skip(ANIMALS, link=link), found=FOUND)

    assert reply.event_type == "draft_applied", reply.content
    assert "dışarıda kaldı" not in reply.content, reply.content
    assert "seçim yap" not in reply.content, reply.content
    # Nothing holds the plan. A saved skip is itself judged on the finished video, not here.
    assert chat.readiness()["ready"] is True
    assert set(chat.unready()) <= {"r4"}
    everything = {row["requirement_id"]: row for row in chat.readiness()["requirements"]}["r2"]
    assert (everything["disposition"], everything["reason"]) == (
        "executable",
        "İstediğin gibi 21 klibinden 1 tanesi dışarıda. Kalanların hepsi var.",
    )

    built = await _rebuild(monkeypatch, chat)
    assert SKIPPED not in built.videos and SKIPPED not in built.recipe
    assert len(built.videos) == 10
    assert built.photos == _photos(chat)

    with sync_session() as db:
        job = db.scalars(
            select(Job).where(Job.user_id == chat.user_id, Job.status == "awaiting_device")
        ).one()
        (variant,) = job.assembly_plan["variants"]
        snapshot = job.assembly_plan["creator_brief_binding"]["media_snapshot"]
        binding = SimpleNamespace(media_snapshot=snapshot)
        brief = chat.brief()
        reviewed = _montage_media_use(binding, job, variant, brief)
    assert reviewed["unused_media_ids"] == reviewed["skipped_media_ids"] == (SKIPPED,)
    receipt = _everything(build_receipts(brief.live(), PlanFacts(**reviewed)), "r2")
    assert receipt.status == "met"
    assert receipt.reason == "I left out 1 of your 11 clips, as you asked. The rest are all in."


# -- what counts as asked for -------------------------------------------------------------------


def _everything(receipts, requirement_id="r1"):  # noqa: ANN001, ANN202
    return next(r for r in receipts if r.requirement_id == requirement_id)


def _brief(*rows: dict) -> CreativeBrief:
    return CreativeBrief(
        version=1,
        requirements=[
            BriefRequirement(**{"id": f"r{number}", **row}) for number, row in enumerate(rows, 1)
        ],
    )


def _strategy(*skipped: str, link: str | None = None, left_out: tuple[str, ...] | None = None):  # noqa: ANN202
    """Three videos and two photos; ``left_out`` is what the plan leaves out (default: the skip)."""
    out = skipped if left_out is None else left_out
    return {
        "media_scope": "selected",
        "selected_media_ids": [m.media_id for m in MANIFEST.media if m.media_id not in out],
        "resolved_clip_intents": [
            {
                "intent_id": "i1",
                "op": "exclude",
                "attribute": ANIMALS,
                "status": "resolved",
                "requirement_id": link,
                "assignments": [{"media_id": media_id, "confidence": 0.9} for media_id in skipped],
            }
        ],
    }


MANIFEST = SimpleNamespace(
    media=[
        *(SimpleNamespace(media_id=f"clip-{number}", kind="video") for number in (1, 2, 3)),
        *(SimpleNamespace(media_id=f"asset-{number}", kind="image") for number in (1, 2)),
    ]
)


def _judged(strategy: dict, brief: CreativeBrief):  # noqa: ANN202
    facts = PlanFacts(**_draft_media_use(strategy, MANIFEST, brief))
    receipt = _everything(build_receipts(brief.live(), facts))
    return receipt.status, receipt.reason


def test_only_the_skipped_clip_leaves_the_count() -> None:
    """Failure mode 3: clip-2 is missing and nobody asked for that."""
    brief = _brief(ALL_ROW, SKIP_ROW)
    assert _judged(_strategy("clip-3", left_out=("clip-2", "clip-3")), brief) == (
        "partial",
        "Left out 1 of your 4 clips",
    )
    # Control: the same plan with no skip at all counts both.
    unasked = _strategy(left_out=("clip-2", "clip-3"))
    assert _judged(unasked, brief) == ("partial", "Left out 2 of your 5 clips")


def test_a_later_use_them_all_is_not_overruled_in_silence() -> None:
    """Failure mode 5. The skip row declares its ask, or shares its words."""
    first = {**SKIP_ROW, "source_turn_id": "turn-2"}
    after_all = {**ALL_ROW, "description": "Hepsini kullan", "source_turn_id": "turn-3"}
    brief = _brief({**ALL_ROW, "source_turn_id": "turn-1"}, first, after_all)
    for link in ("r2", None):
        strategy = _strategy("clip-3", link=link)
        assert skipped_clip_ids(strategy, brief) == ()
        assert _judged(strategy, brief) == ("partial", "Left out 1 of your 5 clips")


@pytest.mark.parametrize("order", [(ALL_ROW, SKIP_ROW), (SKIP_ROW, ALL_ROW)])
def test_use_them_all_but_not_that_one_in_one_message(order) -> None:
    """Failure mode 6, whichever of the two the extractor writes first."""
    brief = _brief(*({**row, "source_turn_id": "turn-1"} for row in order))
    assert skipped_clip_ids(_strategy("clip-3"), brief) == ("clip-3",)


def test_no_photos_beside_a_skipped_clip() -> None:
    """Failure mode 8."""
    brief = _brief(ALL_ROW, NO_PHOTOS_ROW, SKIP_ROW)
    photos = ("asset-1", "asset-2")
    assert _judged(_strategy("clip-3", left_out=("clip-3", *photos)), brief) == (
        "met",
        "I left out 3 of your 5 clips, as you asked. The rest are all in.",
    )
    # The skip alone never rules the photos out.
    brief = _brief(ALL_ROW, SKIP_ROW)
    assert _judged(_strategy("clip-3", left_out=("clip-3", *photos)), brief) == (
        "partial",
        "Left out 2 of your 4 clips",
    )
    # The planner's own skip for the photos adds nothing to "no photos" (KRI-1936's sentence).
    brief = _brief(ALL_ROW, NO_PHOTOS_ROW)
    assert _judged(_strategy(*photos), brief) == (
        "met",
        "All your videos are in. Your photos are left out, as you asked.",
    )


def test_a_skip_that_did_not_happen_is_not_said_to_have() -> None:
    """Failure mode 9: clip-3 still plays, so every clip is in."""
    assert _judged(_strategy("clip-3", left_out=()), _brief(ALL_ROW, SKIP_ROW)) == ("met", None)


def test_a_skip_still_in_question_takes_nothing_out() -> None:
    """Failure mode 3 again: the creator has not said yet which clip it is."""
    strategy = _strategy("clip-3")
    strategy["resolved_clip_intents"][0]["status"] = "needs_creator"
    assert _judged(strategy, _brief(ALL_ROW, SKIP_ROW)) == ("partial", "Left out 1 of your 5 clips")
