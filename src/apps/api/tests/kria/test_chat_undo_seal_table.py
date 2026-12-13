"""Guard: which phone chat edits "undo that" can put back exactly (KRI-1384).

A chat turn is undoable only when ``kria_editor_undo.seal`` replays its restore record over the
turn's own draft and gets back what the creator had. Each phone probe of the parity guard is
compiled and sealed over a clean editor, the way ``kria_runtime`` seals a committed turn.

Ways this can fail, each caught below:
* a new chat op lands and does not seal, so chat silently refuses to undo it while
  docs/reviews/kri-1384/chat-undo.md still says every group seals;
* an op that sealed stops sealing (the restore record lost a lane), so undo quietly disappears;
* an op listed as not sealing starts sealing, so the doc and this table understate undo;
* ``seal`` raises instead of answering None (it must never fail a chat turn);
* a restore that must take a key away (a caption line override, the all-lines size, the
  captions' animation default) keeps the chat's value, because a commit's None means "leave it";
* a lane read off the variant (picture blocks) lacks the schema defaults the replayed rows carry,
  so an exact restore compares unequal;
* a lane no plan-review section owns (``orientation``, ``landscape_fit``) is left out of the
  record, so the turn cannot be undone;
* the record holds the creator's song as it plays, not their ``user_song`` section, so the undo
  pins the song's end as one they set (``creator_end_s``);
* a refusal that only holds for the probe's data (a video with no title yet, a picture row the
  commit schema rejects) hides that the same op seals on a saved video;
* the photo placement op writes the card lane and the cuts' removed flags but its restore
  record holds neither, so "undo that" after "put my photos on top" keeps the cards (or after
  "make photo 2 full screen" keeps the cut gone): the card lane must come back with the same
  ids, order and times, and every cut with the same removed flag, in both directions;
* a video with no card lane before the turn keeps the chat's cards after the undo, because a
  commit's None means "leave it": the record must hold an empty lane, which a commit writes;
* two photo ops in one bundle undo as one turn, back to the state before the first;
* a card lane the commit schema rejects makes ``seal`` raise instead of answering None.
"""

from __future__ import annotations

import copy
import dataclasses
from typing import Any

import pytest

from app.services import kria_editor_undo
from app.services.kria_editor_ops import (
    _clip_label_links,
    editor_payload_dump,
    merge_editor_draft,
)
from tests.evals.request_following.author_action_fixtures import (
    PHONE_OP_PROBES,
    SCENARIOS,
    Scenario,
    build,
)

# Turns chat refuses to undo, as "group.op [lanes the turn writes]", and why replaying the record
# does not give back exactly what the creator had (the same table is in
# docs/reviews/kri-1384/chat-undo.md).
NOT_SEALED = {
    "text_authoring.set_title [title]": (
        "the video has no title yet: the compiler records the old title only from `intro_text`, "
        "and a commit cannot clear a title"
    ),
    "clip_add_remove.remove_visual_media [visual_blocks]": (
        "the probe's picture row has no `asset_id` / `src_gcs_path`, so the commit schema "
        "rejects the pre-turn row"
    ),
}


def _titled(variant: dict[str, Any]) -> None:
    variant["intro_text"] = "Harbour run"


def _saved_rows(base: Any) -> Any:  # noqa: ANN401
    """``base``'s picture blocks as a Save stores them (the commit schema requires these)."""

    def apply(variant: dict[str, Any]) -> None:
        base(variant)
        for row in variant["visual_blocks"]:
            row["asset_id"] = row["id"]
            row["src_gcs_path"] = f"generative-jobs/job/sources/{row['id']}.jpg"
            row["display_mode"] = "overlay"

    return apply


# The parity guard's probes; an undo turn itself stores no record, so it is not sealed.
PROBES = [
    p for p in (*SCENARIOS, *PHONE_OP_PROBES) if p.reference[0]["op"] != kria_editor_undo.UNDO_OP
]


def _label(probe: Scenario) -> str:
    return f"{probe.group}.{probe.reference[0]['op']}"


def _turn(probe: Scenario) -> dict[str, Any] | None:
    """The probe compiled and sealed over a clean editor: its label, the sealed record (or
    None), the draft it wrote and the built scenario."""
    built = build(probe)
    compiled = built["compiled"]
    if built["probe"].get("compiles") is not True or compiled is None:
        return None
    job, variant = built["job"], built["variant"]
    payload = editor_payload_dump(compiled.payload)
    lanes = ",".join(sorted(kria_editor_undo._edit_lanes(payload)))  # noqa: SLF001
    written = merge_editor_draft({}, payload)
    record = kria_editor_undo.chat_record(
        payload,
        compiled.before,
        turn_id="turn",
        base_job_id=str(job.id),
        timeline_rebase=compiled.timeline_rebase,
        clip_bar_ids=frozenset(_clip_label_links(job, variant)),
    )
    sealed = kria_editor_undo.seal(
        record,
        job=job,
        saved=variant,
        prior={},
        written=written,
        before=compiled.before,
        changes=compiled.changes,
    )
    return {
        "turn": f"{_label(probe)} [{lanes}]",
        "sealed": sealed,
        "written": written,
        "built": built,
        "record": record,
    }


def _sealed(probe: Scenario) -> tuple[str, bool] | None:
    turn = _turn(probe)
    return None if turn is None else (turn["turn"], turn["sealed"] is not None)


@pytest.mark.parametrize("probe", PROBES, ids=lambda p: f"{_label(p)}-{p.fixture_id}")
def test_a_phone_chat_edit_seals_unless_listed(probe: Scenario, prod_profile) -> None:
    verdict = _sealed(probe)
    if verdict is None:
        pytest.skip("the probe does not compile on a phone (the parity guard owns that)")
    turn, sealed = verdict
    if turn in NOT_SEALED:
        assert not sealed, f"{turn} now seals: drop it from NOT_SEALED and chat-undo.md"
    else:
        assert sealed, (
            f"{turn} does not seal, so chat refuses to undo it: fix its restore "
            "record or list it in NOT_SEALED and docs/reviews/kri-1384/chat-undo.md"
        )


def _probe(group: str, op: str) -> Scenario:
    return next(p for p in PROBES if p.group == group and p.reference[0]["op"] == op)


# The data-dependent refusals above, on the video a creator actually has.
ON_A_SAVED_VIDEO = {
    "a video with a title": dataclasses.replace(
        _probe("text_authoring", "set_title"), variant=_titled
    ),
    "picture rows as a Save stores them": dataclasses.replace(
        _probe("clip_add_remove", "remove_visual_media"),
        variant=_saved_rows(_probe("clip_add_remove", "remove_visual_media").variant),
    ),
}


@pytest.mark.parametrize("case", sorted(ON_A_SAVED_VIDEO))
def test_a_refusal_that_depends_on_the_probe_data_seals_on_a_saved_video(
    case: str, prod_profile
) -> None:
    verdict = _sealed(ON_A_SAVED_VIDEO[case])
    assert verdict is not None, f"{case}: the probe no longer compiles"
    turn, sealed = verdict
    assert turn in NOT_SEALED, f"{case}: {turn} seals on the probe data too; drop this case"
    assert sealed, f"{case}: {turn} does not seal even on a saved video ({NOT_SEALED[turn]})"


def _retimed(variant: dict[str, Any]) -> None:
    """The cut times follow the lengths and removed flags, as a saved edit's do, in both copies."""
    slots = variant["user_timeline"]["slots"]
    clock = 0.0
    for row in slots:
        row["output_start_s"] = clock
        if not row.get("removed"):
            clock += float(row["duration_s"])
        row["output_end_s"] = clock
    variant["guided_draft_slots"] = copy.deepcopy(slots)


def _photos(*slot_indexes: int) -> Any:  # noqa: ANN401
    """The probe footage with a still photo cut full screen at each of ``slot_indexes``."""

    def apply(variant: dict[str, Any]) -> None:
        slots = variant["user_timeline"]["slots"]
        for index in slot_indexes:
            slots[index].update(
                media_kind="image", duration_s=2.0, source_duration_s=None, in_s=0.0
            )
        _retimed(variant)

    return apply


def _photos_on_top(variant: dict[str, Any]) -> None:
    """The photo already moved on top by the overlay op: its cut removed, its card in the lane."""
    _photos(1)(variant)
    moved = _turn(PHOTO_TURNS["overlay, no card lane before"])
    assert moved is not None, "the overlay probe no longer compiles"
    variant["user_timeline"]["slots"][1]["removed"] = True
    variant["phone_timed_cards"] = copy.deepcopy(moved["written"]["phone_timed_cards"])
    _retimed(variant)


PHOTO_ON_TOP = _probe("photo_placement", "set_photo_placement")
# Every direction and shape of the photo placement turn, as the creator can ask it.
PHOTO_TURNS = {
    "overlay, no card lane before": dataclasses.replace(PHOTO_ON_TOP, variant=_photos(1)),
    "full screen, cards on top before": dataclasses.replace(
        PHOTO_ON_TOP,
        say="Make the photo full screen.",
        reference=[{"op": "set_photo_placement", "placement": "full_screen"}],
        variant=_photos_on_top,
    ),
    "two photo ops in one bundle": dataclasses.replace(
        PHOTO_ON_TOP,
        say="Put the first photo on top, then the second.",
        reference=[
            {"op": "set_photo_placement", "placement": "overlay", "media_ids": ["H1"]},
            {"op": "set_photo_placement", "placement": "overlay", "media_ids": ["H3"]},
        ],
        variant=_photos(1, 3),
    ),
}


def _rows(lane: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    return [row for row in lane or [] if isinstance(row, dict)]


@pytest.mark.parametrize("case", sorted(PHOTO_TURNS))
def test_undoing_a_photo_placement_turn_puts_back_the_cards_and_the_cuts(
    case: str, prod_profile
) -> None:
    turn = _turn(PHOTO_TURNS[case])
    assert turn is not None, f"{case}: the probe no longer compiles"
    assert turn["sealed"] is not None, f"{case}: {turn['turn']} does not seal"
    built = turn["built"]
    _, undone = kria_editor_undo._replay(turn["sealed"], turn["written"], "")  # noqa: SLF001
    variant = built["variant"]
    assert _rows(undone.get("phone_timed_cards")) == _rows(variant.get("phone_timed_cards")), (
        f"{case}: the card lane (ids, order, times) did not come back"
    )
    assert "phone_timed_cards" in undone, f"{case}: a lane with no cards before must be cleared"
    before_removed = [bool(s.get("removed")) for s in variant["user_timeline"]["slots"]]
    assert [bool(s.get("removed")) for s in undone["timeline_slots"]] == before_removed, (
        f"{case}: a cut's removed flag did not come back"
    )


def test_sealing_a_photo_turn_answers_none_on_a_card_lane_the_commit_schema_rejects(
    prod_profile,
) -> None:
    built = build(PHOTO_ON_TOP)
    compiled = built["compiled"]
    payload = editor_payload_dump(compiled.payload)
    before = {**compiled.before, "phone_timed_cards": "not a lane"}
    record = kria_editor_undo.chat_record(
        payload, before, turn_id="turn", base_job_id=str(built["job"].id)
    )
    sealed = kria_editor_undo.seal(
        record,
        job=built["job"],
        saved=built["variant"],
        prior={},
        written=merge_editor_draft({}, payload),
        before=before,
        changes=compiled.changes,
    )
    assert sealed is None
