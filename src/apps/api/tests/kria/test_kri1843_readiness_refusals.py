"""Approval readiness reads the chat's earlier "I can't" the draft was judged on (KRI-1843 D).

Under approval readiness (on in production) a remake's draft is judged by `assess_readiness`, not
by its receipts. The asks the chat already refused are decided once, when the draft is judged
(`recorded_refusals.recorded_refusal_ids`), and pinned on its brief binding
(`BriefBinding.recorded_refusal_ids`) for every re-check. The journey is
`test_kri1843_remake_after_chat_edits_postgres.py::test_redo_under_approval_readiness_says_couldnt_and_approves`;
these pin the edges it can't.

Ways it can go wrong (written before the code):

1. A pinned ask nothing checked stays ``unverified`` / ``evidence_missing``, so the remake is held,
   or approved while its card lists the ask under "have a look".
2. A pinned id replaces a checker's own verdict: a title whose words the draft has, or lacks, or
   an id with no live ask adds a row.
3. The declined line is English in a Turkish chat.
4. A binding rebuilt with a new media snapshot or research (`BriefBinding.rebound`: a dragged clip
   order, narrowed research) drops the pinned ids or fails its digest check; a binding with none
   gains the field.

Pinning behind `KRIA_PINNED_REFUSALS_WRITE_ENABLED` (Tadic, 2026-12-18: Fly deploys machines in a
rolling update, and a worker without `recorded_refusal_ids` rejects a binding that has it, since
the model forbids unknown fields), written before the switch:

5. With the switch off a draft is saved in the new format, so an old api or worker still running
   mid-deploy rejects it.
6. A reader follows the switch instead of the saved binding: after a rollback (switch off) a draft
   saved with pinned ids is re-checked without them, so its report no longer matches and her tap
   fails; or with the switch on a draft saved without ids is re-checked with the thread's.
7. A binding saved without ids gains the field when rebuilt (dragged clip order, narrowed
   research) with the switch on or off.
(The journeys with the switch off, on, and flipped before her tap are in
`test_kri1843_remake_after_chat_edits_postgres.py`.)
"""

from __future__ import annotations

import pytest
from pydantic import ConfigDict, ValidationError, create_model

from app.config import settings
from app.kria.approval_readiness import APPROVABLE, assess_readiness
from app.kria.brief import BriefRequirement, CreativeBrief
from app.kria.brief_binding import BriefBinding
from app.kria.brief_checks import is_said_cant_before_reason
from app.kria.recorded_refusals import SAID_CANT_BEFORE
from app.kria.reply_language import reply_language_for
from tests.kria.test_brief_checks_speaker_background import (  # noqa: F401
    CREATOR,
    TAKE,
    _gate,
    _manifest,
)
from tests.kria.test_kri1235_render_promises_approvable import (  # noqa: F401
    Q1_STRATEGY,
    q1_prod,
)

ASKED = "turn-asked"
LOGO = BriefRequirement(
    id="r6",
    kind="style",
    scope="global",
    description="a 3D logo that flies and spins",
    source_turn_id=ASKED,
)


def _title(rid: str, literal: str) -> BriefRequirement:
    return BriefRequirement(
        id=rid,
        kind="text",
        scope="title",
        description="Start with a big title",
        literal=literal,
        source_turn_id=ASKED,
    )


HAS_WORDS = _title("r1", Q1_STRATEGY["opening_title"])
LACKS_WORDS = _title("r2", "Words this draft never draws")


def _assess(*reqs: BriefRequirement, refused: tuple[str, ...] = ()) -> tuple[dict, dict]:
    report = assess_readiness(
        CreativeBrief(version=1, requirements=list(reqs)),
        dict(Q1_STRATEGY),
        media={"clip_paths": [TAKE]},
        manifest=_manifest(),
        creator_id=CREATOR,
        protected_regions=[],
        protected_marks=True,
        recorded_refusals=refused,
    )
    return report, {row["requirement_id"]: row for row in report["requirements"]}


# -- 1: a refused ask nothing checked is declined with the chat's answer ------------------------


@pytest.mark.usefixtures("q1_prod")
def test_readiness_declines_a_refused_ask_nothing_checked():
    _report, before = _assess(LOGO)
    assert before["r6"]["disposition"] in {"unverified", "evidence_missing"}
    report, after = _assess(LOGO, refused=("r6",))
    assert (after["r6"]["disposition"], after["r6"]["reason"]) == ("declined", SAID_CANT_BEFORE)
    assert after["r6"]["disposition"] in APPROVABLE
    assert report["ready"]


# -- 2: a checker's own verdict stands ----------------------------------------------------------


@pytest.mark.usefixtures("q1_prod")
def test_a_pinned_id_never_replaces_a_checkers_verdict():
    before_report, before = _assess(HAS_WORDS, LACKS_WORDS)
    assert before["r1"]["disposition"] == "executable"
    assert before["r2"]["disposition"] not in {"declined", "executable"}
    after_report, after = _assess(HAS_WORDS, LACKS_WORDS, refused=("r1", "r2", "r9"))
    assert after == before
    assert after_report["digest"] == before_report["digest"]


# -- 3: the chat's language ---------------------------------------------------------------------


@pytest.mark.usefixtures("q1_prod")
def test_the_declined_line_follows_the_chat_language():
    with reply_language_for("tr"):
        _report, rows = _assess(LOGO, refused=("r6",))
    assert rows["r6"]["disposition"] == "declined"
    assert rows["r6"]["reason"] != SAID_CANT_BEFORE
    assert is_said_cant_before_reason(rows["r6"]["reason"])


# -- 4: a rebuilt binding keeps the pinned ids --------------------------------------------------


def test_a_rebuilt_binding_keeps_the_pinned_refusals():
    brief = CreativeBrief(version=1, requirements=[LOGO])
    pinned = BriefBinding.create("thread", brief, recorded_refusal_ids=["r6"])
    plain = BriefBinding.create("thread", brief)
    assert pinned.digest != plain.digest
    assert "recorded_refusal_ids" not in plain.model_dump(mode="json")
    for rebuilt in (
        pinned.rebound(media_snapshot={"clip_paths": [TAKE]}),
        pinned.rebound(prepared_research={"status": "ready"}),
    ):
        stored = BriefBinding.model_validate(rebuilt.model_dump(mode="json"))
        assert stored.recorded_refusal_ids == ["r6"]


# -- 5-7: the saved format and the pin-writes switch --------------------------------------------

# The binding as a reader from before KRI-1843 D parses it: the same fields without
# `recorded_refusal_ids`, unknown fields rejected (`extra="forbid"`).
_OldReaderBinding = create_model(
    "_OldReaderBinding",
    __config__=ConfigDict(extra="forbid", frozen=True),
    **{
        name: (field.annotation, field)
        for name, field in BriefBinding.model_fields.items()
        if name != "recorded_refusal_ids"
    },
)


def old_reader_accepts(stored: dict) -> bool:
    """Whether an api or worker from before KRI-1843 D can still read this saved binding."""
    try:
        _OldReaderBinding.model_validate(stored)
    except ValidationError:
        return False
    return True


def test_an_old_reader_takes_only_a_binding_without_pinned_ids():
    brief = CreativeBrief(version=1, requirements=[LOGO])
    assert old_reader_accepts(BriefBinding.create("thread", brief).model_dump(mode="json"))
    pinned = BriefBinding.create("thread", brief, recorded_refusal_ids=["r6"])
    assert not old_reader_accepts(pinned.model_dump(mode="json"))


@pytest.mark.usefixtures("q1_prod")
@pytest.mark.parametrize("pin_writes", [False, True], ids=["pin_writes_off", "pin_writes_on"])
def test_both_saved_formats_read_the_same_whatever_the_switch(monkeypatch, pin_writes):
    monkeypatch.setattr(settings, "kria_pinned_refusals_write_enabled", pin_writes)
    brief = CreativeBrief(version=1, requirements=[LOGO])
    saved = {
        "old": BriefBinding.create("thread", brief).model_dump(mode="json"),
        "new": BriefBinding.create("thread", brief, recorded_refusal_ids=["r6"]).model_dump(
            mode="json"
        ),
    }
    expected = {"old": ([], "unverified"), "new": (["r6"], "declined")}
    for shape, stored in saved.items():
        binding = BriefBinding.model_validate(stored)
        _report, rows = _assess(LOGO, refused=tuple(binding.recorded_refusal_ids))
        assert (binding.recorded_refusal_ids, rows["r6"]["disposition"]) == expected[shape], shape
        for rebuilt in (
            binding.rebound(media_snapshot={"clip_paths": [TAKE]}),
            binding.rebound(prepared_research={"status": "ready"}),
        ):
            again = rebuilt.model_dump(mode="json")
            assert BriefBinding.model_validate(again).recorded_refusal_ids == expected[shape][0]
            assert old_reader_accepts(again) == (shape == "old"), shape
