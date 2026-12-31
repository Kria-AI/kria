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
10. The finished video's review says "the rest are all in" having counted the videos only, so a
    photo that went missing by mistake is never reported (Tadic's review of #3000).
11. "Use them all after all" changes the first ask in place (``brief.apply_updates`` keeps its id
    and place), or the old skip was never saved: the older skip still justifies the removal.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.database import sync_session
from app.kria.brief import BriefRequirement, BriefUpdate, CreativeBrief, apply_updates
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
        # Failure mode 10: the same video with one photo gone that nobody asked to leave out.
        timeline = variant["story_timeline"]
        lost = next(row["media_id"] for row in timeline if row["kind"] == "image")
        short = {
            **variant,
            "story_timeline": [row for row in timeline if row["media_id"] != lost],
        }
        missing = _montage_media_use(binding, job, short, brief)
    assert reviewed["unused_media_ids"] == reviewed["skipped_media_ids"] == (SKIPPED,)
    receipt = _everything(build_receipts(brief.live(), PlanFacts(**reviewed)), "r2")
    assert receipt.status == "met"
    assert receipt.reason == "I left out 1 of your 21 clips, as you asked. The rest are all in."
    receipt = _everything(build_receipts(brief.live(), PlanFacts(**missing)), "r2")
    assert (receipt.status, receipt.reason) == ("partial", "Left out 1 of your 20 clips")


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


def _turn(brief: CreativeBrief | None, turn: str, *updates: dict) -> CreativeBrief:
    """One message's asks, saved the way the server saves them."""
    version = brief.version if brief is not None else 0
    rows = [
        BriefUpdate(**row, expected_version=version)
        if row.get("operation")
        else BriefUpdate(operation="add", **row)
        for row in updates
    ]
    return apply_updates(brief, rows, source_turn_id=turn).model_copy(
        update={"version": version + 1}
    )


def _changed(target: str, row: dict) -> dict:
    return {**row, "operation": "change", "target_requirement_id": target}


ALL_AGAIN = {**ALL_ROW, "description": "Yine de hepsini kullan"}


@pytest.mark.parametrize("link", ["r2", None], ids=["declared", "same-words"])
def test_use_them_all_after_all_changed_in_place(link) -> None:
    """Failure mode 11: the first ask is changed, keeps its id and place, and is now the newer."""
    strategy = _strategy("clip-3", link=link)
    asked = _turn(_turn(None, "turn-1", ALL_ROW), "turn-2", SKIP_ROW)
    assert skipped_clip_ids(strategy, asked) == ("clip-3",)

    after_all = _turn(asked, "turn-3", _changed("r1", ALL_AGAIN))
    assert [req.id for req in after_all.live()] == ["r1", "r2"]
    assert skipped_clip_ids(strategy, after_all) == ()
    assert _judged(strategy, after_all) == ("partial", "Left out 1 of your 5 clips")

    # And back again: a skip said, or said anew, after that counts.
    anew = _turn(
        _turn(after_all, "turn-4", {**SKIP_ROW, "description": "x"}),
        "turn-5",
        _changed("r2", SKIP_ROW),
    )
    assert skipped_clip_ids(strategy, anew) == ("clip-3",)


def test_an_ask_changed_before_the_skip_is_not_newer() -> None:
    """Control for 11: "use all" was changed in place first, the skip came after."""
    brief = _turn(None, "turn-1", ALL_ROW, {"kind": "text", "scope": "global", "literal": "Deneme"})
    brief = _turn(_turn(brief, "turn-2", _changed("r1", ALL_AGAIN)), "turn-3", SKIP_ROW)
    assert skipped_clip_ids(_strategy("clip-3", link="r3"), brief) == ("clip-3",)


def test_all_except_one_said_by_changing_the_first_ask() -> None:
    """Failure mode 6 again: "all of them, but not that one" changes the first ask and adds a skip
    in the same message."""
    brief = _turn(_turn(None, "turn-1", ALL_ROW), "turn-2", _changed("r1", ALL_AGAIN), SKIP_ROW)
    assert skipped_clip_ids(_strategy("clip-3", link="r2"), brief) == ("clip-3",)


def test_an_old_skip_that_was_never_saved() -> None:
    """Failure mode 11: no saved ask holds the skip, so only the opening "use all" is older."""
    strategy = _strategy("clip-3")
    opening = _turn(None, "turn-1", ALL_ROW)
    assert skipped_clip_ids(strategy, opening) == ("clip-3",)
    title = {"kind": "text", "scope": "global", "literal": "Deneme"}
    for after_all in (
        _turn(opening, "turn-3", _changed("r1", ALL_AGAIN)),
        _turn(_turn(None, "turn-1", title), "turn-3", ALL_ROW),
    ):
        assert skipped_clip_ids(strategy, after_all) == ()
        facts = PlanFacts(**_draft_media_use(strategy, MANIFEST, after_all))
        (use_all,) = (req.id for req in after_all.live() if req.kind == "select")
        receipt = _everything(build_receipts(after_all.live(), facts), use_all)
        assert (receipt.status, receipt.reason) == ("partial", "Left out 1 of your 5 clips")


def test_an_untouched_ask_is_stored_as_before() -> None:
    brief = _turn(_turn(None, "turn-1", ALL_ROW), "turn-2", SKIP_ROW)
    assert all("restated_after" not in req.model_dump(mode="json") for req in brief.requirements)


# -- the finished video's count -----------------------------------------------------------------


def _finished(*, shown: tuple[str, ...], visuals: list | None, skipped: tuple[str, ...] = ()):  # noqa: ANN202
    """Three videos and two photos, as a finished phone montage records them."""
    snapshot = {"clip_paths": [f"users/u/clip-{number}" for number in (1, 2, 3)]}
    if visuals is not None:
        snapshot["visuals"] = visuals
    job = SimpleNamespace(
        all_candidates={"creator_strategy": _strategy(*skipped)}, assembly_plan={}
    )
    timeline = [
        {
            "media_id": media_id.removeprefix("asset-"),
            "kind": "image" if media_id.startswith("asset-") else "video",
        }
        for media_id in shown
    ]
    brief = _brief(ALL_ROW, SKIP_ROW)
    use = _montage_media_use(
        SimpleNamespace(media_snapshot=snapshot), job, {"story_timeline": timeline}, brief
    )
    receipt = _everything(build_receipts(brief.live(), PlanFacts(**use)))
    return receipt.status, receipt.reason


PHOTOS = [{"media_id": f"asset-{number}", "kind": "image"} for number in (1, 2)]


def test_the_finished_video_counts_the_photos_too() -> None:
    """Failure mode 10, with its controls."""
    skipped = ("clip-3",)
    videos = ("clip-1", "clip-2")
    assert _finished(shown=(*videos, "asset-1", "asset-2"), visuals=PHOTOS, skipped=skipped) == (
        "met",
        "I left out 1 of your 5 clips, as you asked. The rest are all in.",
    )
    # asset-2 went missing and nobody asked for that.
    assert _finished(shown=(*videos, "asset-1"), visuals=PHOTOS, skipped=skipped) == (
        "partial",
        "Left out 1 of your 4 clips",
    )
    # The photo itself is the one that was skipped.
    shown = (*videos, "clip-3", "asset-1")
    assert _finished(shown=shown, visuals=PHOTOS, skipped=("asset-2",)) == (
        "met",
        "I left out 1 of your 5 clips, as you asked. The rest are all in.",
    )


def test_unknown_photos_are_never_said_to_be_in() -> None:
    """Failure mode 10: a snapshot that does not name the photos."""
    shown = ("clip-1", "clip-2", "asset-1")
    assert _finished(shown=shown, visuals=None, skipped=("clip-3",)) == (
        "met",
        "Clips left out as you asked: 1.",
    )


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
