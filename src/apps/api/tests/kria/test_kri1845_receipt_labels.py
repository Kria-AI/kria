"""KRI-1845 PR B: a Turkish chat said "Kısmen yapıldı" where nothing was partly done.

Prod thread 2ca58f36-034d-40eb-8c2f-5dc84c9e6e29 (Talking, TestFlight 2236, 2026-12-16), read
read-only with `scripts/admin.py --prod GET creation-threads/<id>/events|turns`:

* Item 2, before any video (draft revision 0, 19:18:33Z). The creator wrote "Bu videodan
  konuşmalı bir video yap. Altyazılar Türkçe olsun." The reply text was right ("- Videoda
  yapılacak: Altyazılar Türkçe olsun. (...)"), but the collapsed payload listed r2 in
  `reply_rows`, and r2's receipt is the Talking captions render promise stored as
  partial / checked. The iPhone draws every `reply_rows` receipt that is partial and checked as a
  "Partly done" row (`ReplyDetailsPresentation`, TR "Kısmen yapıldı"), so a plan the render
  carries out read as half done.
* Item 3, a correction (turn cfaa5f85, draft revision 8, 19:49:40Z). After a "make it more fun"
  edit the creator wrote "Hayır, onu demedim. Sadece altyazıları büyüt, başka hiçbir şeye
  dokunma". The ops removed the fun changes and made the captions bigger. The brief writer
  amended r2 ("Altyazılar Türkçe olsun, tüm altyazıları biraz yukarı taşı" + ", altyazıları
  büyüt"), so the editor binding judged the whole amended ask against this turn's diff: the
  caption move, asked and done two turns earlier, found no entry and read as missed. Stored:
  reply_lead "Kısmen yapıldı.", r2 partial / checked "Altyazı animasyonu kaldırıldı; Altyazı
  boyutu değişti". The plan's guess (a typed "touch nothing else" requirement) is not what
  happened: the turn had one requirement, r2.

Real: `build_receipts` on a phone Talking draft's facts, `render_promise_ids`, the reply composer
and `collapsed_reply_fields`; the editor binding (`bind_editor_receipts`, and the ask ledger the
prod default runs) over the turn's stored editor diff. No model call, no mock. The brief rows of
revision 8 are rebuilt from the stored brief of revision 9 (which only adds "ve sarı yap" and its
colour), and the binding reproduces prod's stored reason word for word.

Ways the fix can fail, each pinned below:
 1. a render promise is still a `reply_rows` row the phone draws as "Partly done" (item 2);
 2. the promise vanishes from the collapsed reply instead of being listed as planned;
 3. a captions ask Nova can't fully do (a real "Partly") leaves the rows too;
 4. the reply text (`content`, what the web and older builds show) changes;
 5. a Turkish or German chat gets an English "Will do at render" heading;
 6. a correction still reads "Kısmen" because of a part an earlier turn asked (item 3), on the
    ask ledger (prod) or the legacy binding;
 7. the turn's own new part, not done, reads "Yapıldı" (wrong-content control);
 8. an earlier part this turn broke (captions moved to the bottom) reads "Yapıldı";
 9. an ask re-stated with nothing new reads "Yapıldı" for a turn that did not touch it;
10. a requirement new this turn loses any of its checks.
"""

from __future__ import annotations

import dataclasses

import pytest

from app.config import settings
from app.kria import brief_checks as bc
from app.kria.ask_ledger import editor_ledger
from app.kria.brief import BriefRequirement, CreativeBrief
from app.kria.contracts import RequirementReceipt
from app.kria.editor_receipts import bind_editor_receipts, receipt_lead
from app.kria.reply_details import collapsed_reply_fields
from app.kria.reply_language import bind_reply_language, release_reply_language
from app.services.client_protocol import clear_request_context
from app.services.kria_editor_ops_diff import DiffEntry, DiffTarget, EditorDiff
from tests._prod_profile import PROD_VERIFIED_FEATURES, apply_prod_profile

FIRST_TURN = "881b58db-b6c7-47f9-b99d-ed8a5f53f219"
MOVE_TURN = "787eb0a8-6a80-4596-aeef-2bdfbb522754"  # 19:32:04, "Tüm altyazıları biraz yukarı taşı."
FIX_TURN = "cfaa5f85-98dc-4683-979a-6a6cd2be6392"  # 19:49:18, the correction
CAPTIONS_PROMISE_TR = (
    "Çekimindeki her ses altyazıya girer, kamera dışındaki sesler de; altyazılar Türkçe olacak, "
    "bunu bitmiş videoda kontrol edeceğim"
)
# Event 7's `content` (draft revision 0), as stored.
PROD_FIRST_DRAFT = (
    f"- Videoda yapılacak: Altyazılar Türkçe olsun. ({CAPTIONS_PROMISE_TR})\n"
    "Bunlara videoda bir göz at:\n"
    "- Bu videodan konuşmalı bir video yap."
)
STRATEGY = {"edit_format": "subtitled", "audio_strategy": "original_audio"}


@pytest.fixture(autouse=True)
def prod(monkeypatch):
    apply_prod_profile(monkeypatch)
    clear_request_context()
    monkeypatch.setattr(settings, "phone_render_verified_features", list(PROD_VERIFIED_FEATURES))


@pytest.fixture
def turkish():
    token = bind_reply_language("tr")
    yield
    release_reply_language(token)


def _req(rid, description, facts, turn, kind="style"):
    return BriefRequirement(
        id=rid,
        kind=kind,
        scope="global",
        description=description,
        facts=facts,
        source_turn_id=turn,
    )


# ---------------------------------------------------------------- item 2: a plan, not "Partly"

FIRST_BRIEF = CreativeBrief(
    version=1,
    requirements=[
        _req("r1", "Bu videodan konuşmalı bir video yap.", {}, FIRST_TURN),
        _req(
            "r2",
            "Altyazılar Türkçe olsun.",
            {"captions": "on", "caption_language": "tr"},
            FIRST_TURN,
        ),
    ],
)


def _talking_facts() -> bc.PlanFacts:
    """A phone Talking draft: no captions drawn yet, the writer captions at render."""
    return dataclasses.replace(
        bc.plan_facts_from_strategy(STRATEGY), phone_talking=True, caption_words_at_render=True
    )


def _first_draft(brief: CreativeBrief = FIRST_BRIEF):
    facts = _talking_facts()
    receipts = bc.build_receipts(brief.live(), facts, include_unchecked=True)
    planned = bc.render_promise_ids(brief.live(), receipts, facts)
    parts = bc.reply_parts_from_receipts(
        brief, receipts, summary="Taslak hazır.", planned_ids=planned
    )
    return receipts, planned, parts, collapsed_reply_fields(parts)


def _phone_partly_rows(fields, receipts) -> list[str]:
    """The asks the iPhone (`ReplyDetailsPresentation`) draws as a "Partly done" row: a receipt
    in `reply_rows`, partial, and checked."""
    rows = set(fields["reply_rows"])
    return [
        r.requirement_id
        for r in receipts
        if r.requirement_id in rows and r.status == "partial" and r.verification != "unchecked"
    ]


def test_the_first_draft_receipts_are_what_prod_stored(turkish):
    receipts, planned, parts, _fields = _first_draft()
    assert [(r.requirement_id, r.status, r.verification, r.reason) for r in receipts] == [
        ("r1", "partial", "unchecked", "Bunu henüz otomatik olarak doğrulayamıyorum."),
        ("r2", "partial", "checked", CAPTIONS_PROMISE_TR),
    ]
    assert planned == {"r2"}
    assert parts.text == PROD_FIRST_DRAFT  # failure 4: content stays what prod showed


def test_a_render_promise_is_never_a_partly_done_row_on_the_phone(turkish):
    receipts, _planned, _parts, fields = _first_draft()
    assert _phone_partly_rows(fields, receipts) == []
    assert "r2" not in fields["reply_rows"]
    assert fields["reply_lead"] == "Bunlara videoda bir göz at."


def test_the_promise_is_listed_as_planned_behind_details(turkish):
    _receipts, _planned, _parts, fields = _first_draft()
    planned = [item for item in fields["reply_details"] if item["kind"] == "planned"]
    assert planned == [
        {
            "kind": "planned",
            "title": "Videoda yapılacak:",
            "lines": [f"Altyazılar Türkçe olsun. ({CAPTIONS_PROMISE_TR})"],
        }
    ]
    look = [item for item in fields["reply_details"] if item["kind"] == "look"]
    assert look[0]["lines"] == ["Bu videodan konuşmalı bir video yap."]


@pytest.mark.parametrize(
    ("language", "title"),
    [("en", "Will do at render:"), ("de", "Passiert beim Erstellen des Videos:")],
)
def test_the_planned_heading_is_in_the_reply_language(monkeypatch, language, title):
    monkeypatch.setattr(settings, "kria_german_replies_enabled", True)
    token = bind_reply_language(language)
    try:
        _receipts, _planned, _parts, fields = _first_draft()
    finally:
        release_reply_language(token)
    [planned] = [item for item in fields["reply_details"] if item["kind"] == "planned"]
    assert planned["title"] == title


def test_a_captions_ask_nova_cannot_fully_do_stays_a_partly_row(monkeypatch, turkish):
    monkeypatch.setattr(settings, "caption_translation_enabled", False)
    brief = CreativeBrief(
        version=1,
        requirements=[
            _req(
                "r2",
                "Altyazılar Almanca olsun.",
                {"captions": "on", "caption_language": "de"},
                FIRST_TURN,
            )
        ],
    )
    receipts, planned, _parts, fields = _first_draft(brief)
    assert planned == frozenset()
    assert _phone_partly_rows(fields, receipts) == ["r2"]
    assert not [item for item in fields["reply_details"] if item["kind"] == "planned"]


# ------------------------------------------------------- item 3: a correction judged on its own


def _fix_requirement(facts=None, description=None) -> BriefRequirement:
    return _req(
        "r2",
        description
        or "Altyazılar Türkçe olsun, tüm altyazıları biraz yukarı taşı, altyazıları büyüt",
        facts
        or {
            "captions": "on",
            "caption_language": "tr",
            "caption_position": "top",
            "caption_size": "large",
        },
        FIX_TURN,
    )


# r2 as it stood before the correction (brief revision 3, the 19:32 move turn).
BEFORE_FIX = _req(
    "r2",
    "Altyazılar Türkçe olsun, tüm altyazıları biraz yukarı taşı",
    {"captions": "on", "caption_language": "tr", "caption_position": "top"},
    MOVE_TURN,
)


def _sfx_removed() -> DiffEntry:
    return DiffEntry(
        "sfx",
        "removed",
        (
            DiffTarget("2aee179ca3db4a38a90a3739b6597878", "sound effect", None, "", None, None),
            DiffTarget("76c181174943476faf565e510510b5c2", "sound effect", None, "", None, None),
        ),
    )


def _size(before=78, after=100) -> DiffEntry:
    return DiffEntry(
        "caption_meta", "size_px", (DiffTarget("size_px", "captions", None, "", before, after),)
    )


def _animation_off() -> DiffEntry:
    phases = {"exit": "none", "loop": "none", "speed": 1.0}
    return DiffEntry(
        "caption_meta",
        "animation_phases",
        (
            DiffTarget(
                "animation_phases",
                "captions",
                None,
                "",
                {**phases, "entrance": "elasticCondensed"},
                {**phases, "entrance": "none"},
            ),
        ),
    )


# Draft revision 8's stored `editor_diff`.
FIX_DIFF = EditorDiff(entries=(_sfx_removed(), _size(), _animation_off()), live_text_count=0)


def _bind(req, diff, *, ledger, prior=None):
    base = RequirementReceipt(requirement_id=req.id, status="partial", verification="unchecked")
    extra = {} if prior is None else {"prior": prior}
    if ledger:
        bound = editor_ledger([req], [base], diff, (), **extra)
        return list(bound.receipts), list(bound.extras)
    receipts, _unbound = bind_editor_receipts([req], [base], diff, (), **extra)
    return receipts, ["x"]


@pytest.mark.parametrize("ledger", [True, False], ids=["ask_ledger", "legacy"])
def test_control_without_the_earlier_ask_the_binding_is_prods(turkish, ledger):
    [receipt], also = _bind(_fix_requirement(), FIX_DIFF, ledger=ledger)
    assert (receipt.status, receipt.verification) == ("partial", "checked")
    assert receipt.reason == "Altyazı animasyonu kaldırıldı; Altyazı boyutu değişti"
    assert receipt_lead([receipt], also_changed=also) == "Kısmen yapıldı."


@pytest.mark.parametrize("ledger", [True, False], ids=["ask_ledger", "legacy"])
def test_a_correction_is_done_when_what_it_asked_is_done(turkish, ledger):
    [receipt], also = _bind(_fix_requirement(), FIX_DIFF, ledger=ledger, prior={"r2": BEFORE_FIX})
    assert (receipt.status, receipt.verification) == ("met", "checked")
    assert receipt.reason == "Altyazı animasyonu kaldırıldı; Altyazı boyutu değişti"
    assert receipt_lead([receipt], also_changed=also) == "Yapıldı."


@pytest.mark.parametrize("ledger", [True, False], ids=["ask_ledger", "legacy"])
def test_wrong_content_the_new_part_not_done_is_never_done(turkish, ledger):
    """The same correction with the size untouched: only the earlier asks' lanes moved."""
    diff = EditorDiff(entries=(_sfx_removed(), _animation_off()), live_text_count=0)
    [receipt], _also = _bind(_fix_requirement(), diff, ledger=ledger, prior={"r2": BEFORE_FIX})
    assert receipt.status != "met"


@pytest.mark.parametrize("ledger", [True, False], ids=["ask_ledger", "legacy"])
def test_an_earlier_part_this_turn_broke_is_never_done(turkish, ledger):
    """The turn also moved the captions to the bottom, against the earlier "up"."""
    moved = DiffEntry(
        "caption_meta", "y_frac", (DiffTarget("y_frac", "captions", None, "", 0.5, 0.88),)
    )
    diff = EditorDiff(entries=(_size(), moved), live_text_count=0)
    [receipt], _also = _bind(_fix_requirement(), diff, ledger=ledger, prior={"r2": BEFORE_FIX})
    assert receipt.status == "partial"


@pytest.mark.parametrize("ledger", [True, False], ids=["ask_ledger", "legacy"])
def test_an_ask_restated_with_nothing_new_is_judged_whole(turkish, ledger):
    """ "Biraz daha yukarı" kept the same typed place: nothing in it is new, so the place is this
    turn's ask, and a turn that only changed the size did not do it."""
    again = _fix_requirement(
        description="Altyazılar Türkçe olsun, tüm altyazıları biraz daha yukarı taşı",
        facts={"captions": "on", "caption_language": "tr", "caption_position": "top"},
    )
    diff = EditorDiff(entries=(_size(),), live_text_count=0)
    [receipt], _also = _bind(again, diff, ledger=ledger, prior={"r2": BEFORE_FIX})
    assert receipt.status != "met"


@pytest.mark.parametrize("ledger", [True, False], ids=["ask_ledger", "legacy"])
def test_a_requirement_new_this_turn_keeps_every_check(turkish, ledger):
    """No earlier version: the move is this turn's ask, so a size-only diff misses it."""
    [receipt], _also = _bind(_fix_requirement(), FIX_DIFF, ledger=ledger, prior={})
    assert (receipt.status, receipt.verification) == ("partial", "checked")
