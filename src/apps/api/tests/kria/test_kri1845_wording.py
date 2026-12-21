"""KRI-1845 PR C: Turkish chat replies that named, offered or split things wrongly.

Read read-only from production (`scripts/admin.py --prod GET creation-threads/<id>/events`):

* Item 5, thread 1e13089c (Talk to Camera, 2026-12-17 09:06:42Z). "Başlığı sarı yap." on a
  two-line opening title (`opening-title` + `opening-title-line-2`, both drawn as the title).
  Reply: "Yapıldı: iki yazı için renk → #FFD60A." The diff counted two targets against two live
  texts and said "both texts" before it looked at what they were. (Montage thread 205cf2de had
  "2 yazı" the same way, with a third text live.)
* Item 6, threads 2ca58f36 (20:07:59Z) and 205cf2de (13:36:01Z, 14:19:15Z). A 3D spinning logo and
  a music suggestion were refused by the editor, each with "Tüm isteğinden yeni bir sürüm
  istersen 'yeniden yap' yaz". The brief writer had filed each as an in-place edit of this turn,
  and the editor refused it with no lane closed on the draft: a remake plans the same edit and
  cannot add either.
* Item 8, thread f65b533f (15:24:13Z). "Bu videolardan Kutsal Vadi gezimin montajını yap. 15
  saniye olsun." The brief filed the first sentence as two asks ("Kutsal Vadi gezimin montajını
  yap." and "Bu videolardan"), and the reply listed each as its own "Yapıldı" row.

Real: the editor compile and receipt binding (`compile_editor_ops`, `bind_editor_receipts`), the
planner's editor revision with the copilot's answer scripted, and the receipt reply composer.
No model call.

Ways the fix can fail, each pinned below:
 1. two lines of one title still read "both texts" / "iki yazı" (item 5);
 2. two real texts stop reading "both texts" (wrong-content control for item 5);
 3. a title line plus another text reads "the title";
 4. a refusal of an in-place edit the brief filed still offers "redo" (item 6);
 5. a refusal because this draft has no lane for it loses the offer (a remake can open it);
 6. with no brief for the turn (the copilot alone read it, KRI-1392) the offer is lost;
 7. one message's done asks still read as separate "Yapıldı" rows (item 8);
 8. a part not done is hidden inside the merged row (a miss is never hidden);
 9. asks from two messages merge;
10. an ask whose words are not in the message is merged into a sentence it is not part of.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.kria import brief_checks as bc
from app.kria import planner
from app.kria.brief import BriefRequirement, CreativeBrief
from app.kria.contracts import RequirementReceipt
from app.kria.reply_language import reply_language_for
from app.routes._copilot import CopilotTurnResponse
from tests.kria.test_kri558_editor_receipts import ROWS, _patch, _req, _turn

# ------------------------------------------------------------ item 5: two lines are one title

TITLE_ROWS = [
    {
        "id": "opening-title",
        "text": "Bu fener sadece",
        "start_s": 0.0,
        "end_s": 4.0,
        "role": "generative_intro",
        "font_family": "Playfair Display",
        "size_px": 140,
        "color": "#FFFFFF",
        "effect": "static",
        "position": "custom",
        "alignment": "center",
        "x_frac": 0.5,
        "y_frac": 0.1474,
    },
    {
        "id": "opening-title-line-2",
        "text": "ışık vermiyor",
        "start_s": 0.0,
        "end_s": 4.0,
        "role": "generative_intro",
        "font_family": "Playfair Display",
        "size_px": 150,
        "color": "#FFFFFF",
        "effect": "static",
        "position": "custom",
        "alignment": "center",
        "x_frac": 0.5,
        "y_frac": 0.2581,
    },
]
YELLOW = _patch(["opening-title", "opening-title-line-2"], {"color": "#FFD60A"})


def test_a_two_line_title_is_the_title_not_two_texts() -> None:
    with reply_language_for("tr"):
        receipts, reply, _ = _turn(
            [_req("style", "Başlığı sarı yap.", scope="title")], [YELLOW], rows=TITLE_ROWS
        )
    assert receipts["r1"].status == "met"
    assert "iki yazı" not in reply and "2 yazı" not in reply
    assert "başlık" in reply


def test_a_two_line_title_beside_another_text_is_still_the_title() -> None:
    other = {**ROWS[1], "id": "part", "start_s": 5.0}
    with reply_language_for("tr"):
        _receipts, reply, _ = _turn(
            [_req("style", "Başlığı sarı yap.", scope="title")],
            [YELLOW],
            rows=[*TITLE_ROWS, other],
        )
    assert "2 yazı" not in reply and "iki yazı" not in reply
    assert "başlık" in reply


def test_control_two_real_texts_are_still_both_texts() -> None:
    _receipts, reply, _ = _turn(
        [_req("style", "Make both texts yellow")], [_patch(["a", "b"], {"color": "#FFD60A"})]
    )
    assert "both texts" in reply


def test_the_title_and_another_text_are_not_the_title() -> None:
    other = {**ROWS[1], "id": "part", "start_s": 5.0}
    _receipts, reply, _ = _turn(
        [_req("style", "Make these yellow")],
        [_patch(["opening-title", "opening-title-line-2", "part"], {"color": "#FFD60A"})],
        rows=[*TITLE_ROWS, other],
    )
    assert "the title" not in reply


# --------------------------------------------- item 6: offer a remake only where it can help

LOGO = "Ekranda uçarak dönen 3 boyutlu bir logo ekle"
LOGO_REFUSAL = "3D, dönen ve uçan animasyonlu logo oluşturmak için sohbette bir işlem yok."


def _refusal(reply: str, rejections: list[dict[str, str]] | None = None) -> CopilotTurnResponse:
    return CopilotTurnResponse(
        intent="reject",
        ops=[],
        confidence=0.5,
        reply=reply,
        outcome="unsupported",
        rejection_reasons=rejections or [],
    )


async def _revision(
    monkeypatch: pytest.MonkeyPatch,
    response: CopilotTurnResponse,
    *,
    requirements: list[BriefRequirement],
    snapshot: dict | None = None,
):
    monkeypatch.setattr(
        planner,
        "_load_editor_target",
        AsyncMock(
            return_value=planner._EditorTarget(
                job_id=uuid.uuid4(), snapshot=snapshot or {}, conversation=[]
            )
        ),
    )
    monkeypatch.setattr(planner, "run_copilot_turn", AsyncMock(return_value=response))
    return await planner._plan_editor_revision(
        SimpleNamespace(rollback=AsyncMock()),
        thread_id=uuid.uuid4(),
        item=SimpleNamespace(id=uuid.uuid4()),
        user_message=LOGO,
        requirements=requirements,
    )


def _logo_ask() -> BriefRequirement:
    return BriefRequirement(
        id="r6", kind="style", scope="global", description=LOGO, source_turn_id="t-logo"
    )


@pytest.mark.asyncio
async def test_a_refused_edit_no_remake_can_add_offers_no_redo(monkeypatch) -> None:
    with reply_language_for("tr"):
        plan = await _revision(monkeypatch, _refusal(LOGO_REFUSAL), requirements=[_logo_ask()])
    assert planner._REDO_OFFER_TR not in plan.response
    assert "yeniden yap" not in plan.response
    assert LOGO_REFUSAL in plan.response


@pytest.mark.asyncio
async def test_a_lane_this_draft_does_not_have_keeps_the_offer(monkeypatch) -> None:
    """A spoken-excerpt montage opens only text and title: its "add a sound" is refused for the
    lane, and a version planned again from the whole request can open it."""
    closed = {
        "op": "add_sfx",
        "reason": "capability_unavailable",
        "detail": "I can't change that on this edit yet.",
    }
    sound = BriefRequirement(
        id="r7", kind="audio", scope="global", description="Add a whoosh", source_turn_id="t-sfx"
    )
    plan = await _revision(
        monkeypatch,
        _refusal("I can't change that on this edit yet.", [closed]),
        requirements=[sound],
        snapshot={"allowed_op_families": ["text", "title"]},
    )
    assert plan.response.endswith(planner._REDO_OFFER)


@pytest.mark.asyncio
async def test_a_lane_closed_on_every_version_offers_no_redo(monkeypatch) -> None:
    """The draft already opens every lane: the refusal is a limit of the op, not of this draft."""
    closed = {
        "op": "patch_overlay",
        "reason": "capability_unavailable",
        "detail": "I can't tilt a picture on this edit yet.",
    }
    plan = await _revision(
        monkeypatch,
        _refusal("I can't tilt a picture on this edit yet.", [closed]),
        requirements=[_logo_ask()],
        snapshot={"allowed_op_families": ["all"]},
    )
    assert planner._REDO_OFFER not in plan.response


@pytest.mark.asyncio
async def test_with_no_brief_for_the_turn_the_refusal_still_offers_redo(monkeypatch) -> None:
    """KRI-1392: with no brief the copilot alone read the message, which may ask for a new
    version; its refusal is the only way to one."""
    plan = await _revision(monkeypatch, _refusal("No can do."), requirements=[])
    assert plan.response == "No can do." + planner._REDO_OFFER


# ------------------------------------------- item 8: one message's done asks are one row

MESSAGE = "Bu videolardan Kutsal Vadi gezimin montajını yap. 15 saniye olsun."
TURN = "561b9c29-0b5d-430e-ba1b-db9f599da216"


def _ask(rid: str, kind: str, description: str, facts: dict, turn: str = TURN) -> BriefRequirement:
    return BriefRequirement(
        id=rid, kind=kind, scope="global", description=description, facts=facts, source_turn_id=turn
    )


def _met(rid: str) -> RequirementReceipt:
    return RequirementReceipt(
        requirement_id=rid, status="met", verification="checked", stage="checked"
    )


# The brief rows as filed (the job's binding), and event 12's receipts (draft revision 0).
SPLIT = CreativeBrief(
    version=1,
    requirements=[
        _ask("r1", "style", "Kutsal Vadi gezimin montajını yap.", {"edit_format": "montage"}),
        _ask("r2", "select", "Bu videolardan", {"all": True}),
        _ask("r3", "timing", "15 saniye olsun.", {"duration_s": 15}),
    ],
)
LENGTH_UNCHECKED = RequirementReceipt(
    requirement_id="r3",
    status="partial",
    verification="unchecked",
    stage="understood",
    reason="Bu taslağın uzunluğunu henüz doğrulayamıyorum.",
)
DRAFT = [_met("r1"), _met("r2"), LENGTH_UNCHECKED]
# Event 12's content, as stored.
PROD_DRAFT = (
    "- Yapıldı: Kutsal Vadi gezimin montajını yap.\n"
    "- Yapıldı: Bu videolardan\n"
    "Bunlara videoda bir göz at:\n"
    "- 15 saniye olsun."
)


def _rows(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("- ")]


def test_control_without_the_message_the_reply_is_prods() -> None:
    with reply_language_for("tr"):
        text, _lead = bc.reply_and_lead_from_receipts(SPLIT, DRAFT)
    assert text == PROD_DRAFT


def test_one_messages_done_asks_are_one_row_in_her_words() -> None:
    with reply_language_for("tr"):
        parts = bc.reply_parts_from_receipts(SPLIT, DRAFT, messages={TURN: MESSAGE})
    assert parts.text == (
        "- Yapıldı: Bu videolardan Kutsal Vadi gezimin montajını yap.\n"
        "Bunlara videoda bir göz at:\n"
        "- 15 saniye olsun."
    )
    assert len(parts.row_ids) == 1


def test_the_finished_video_says_each_sentence_once() -> None:
    """Event 36 (the review): all three done, listed as three rows. Her two sentences are two
    rows: the phone draws a row from one ask's own title, so a merge across sentences would hide
    the length ask behind the montage's title."""
    with reply_language_for("tr"):
        parts = bc.reply_parts_from_receipts(
            SPLIT, [_met("r1"), _met("r2"), _met("r3")], messages={TURN: MESSAGE}
        )
    assert _rows(parts.text) == [
        "- Yapıldı: Bu videolardan Kutsal Vadi gezimin montajını yap.",
        "- Yapıldı: 15 saniye olsun.",
    ]
    assert len(parts.row_ids) == 2 and "r3" in parts.row_ids


def test_a_part_not_done_keeps_its_own_row() -> None:
    short = RequirementReceipt(
        requirement_id="r3",
        status="partial",
        verification="checked",
        stage="checked",
        reason="Video 21 saniye",
    )
    with reply_language_for("tr"):
        parts = bc.reply_parts_from_receipts(
            SPLIT, [_met("r1"), _met("r2"), short], messages={TURN: MESSAGE}
        )
    rows = _rows(parts.text)
    assert "- Yapıldı: Bu videolardan Kutsal Vadi gezimin montajını yap." in rows
    assert any(row.startswith("- Kısmen: 15 saniye olsun.") for row in rows)


def test_asks_from_two_messages_never_merge() -> None:
    later = _ask("r4", "timing", "20 saniye olsun.", {"duration_s": 20}, turn="other")
    brief = CreativeBrief(version=1, requirements=[*SPLIT.requirements[:2], later])
    with reply_language_for("tr"):
        parts = bc.reply_parts_from_receipts(
            brief,
            [_met("r1"), _met("r2"), _met("r4")],
            messages={TURN: MESSAGE, "other": "Aslında 20 saniye olsun."},
        )
    assert _rows(parts.text) == [
        "- Yapıldı: Bu videolardan Kutsal Vadi gezimin montajını yap.",
        "- Yapıldı: 20 saniye olsun.",
    ]


def test_an_ask_not_in_her_words_is_never_merged() -> None:
    paraphrased = _ask("r3", "timing", "Make it 15 seconds long.", {"duration_s": 15})
    brief = CreativeBrief(version=1, requirements=[*SPLIT.requirements[:2], paraphrased])
    with reply_language_for("tr"):
        parts = bc.reply_parts_from_receipts(
            brief, [_met("r1"), _met("r2"), _met("r3")], messages={TURN: MESSAGE}
        )
    assert _rows(parts.text) == [
        "- Yapıldı: Kutsal Vadi gezimin montajını yap.",
        "- Yapıldı: Bu videolardan",
        "- Yapıldı: Make it 15 seconds long.",
    ]
