"""Per-photo placement: a photo's own rule outranks the global one, one resolver for every reader.

Failure modes written first (each is a test below):

* resolver: own > global > full screen; a scope naming no photo (or an ambiguous tail) decides
  nothing; `clip:<uuid>` and `clip:asset-<uuid>` are one photo;
* supersession: a new rule for photo B must not retire the rule for photo A; a later global rule
  retires every per-photo one (else "put all photos on top" after a None answer does nothing);
  a typed clips-only ask retires per-photo rules with the global one;
* a per-photo style requirement is never read as "the creator asked to show this clip";
* writer: 3 photos, 1 on top => 1 card pin + 2 stills in the plan, the record names which;
  global overlay with one photo overridden => that one is a still; every photo overridden =>
  no card at all and no overlay-lane contract;
* readers: the length budget counts only the full-screen photos; the preflight judges the
  overlay subset, not all photos; the plan card (`_edit_visuals`) leaves out only the cards;
* receipts: a per-photo rule is judged on its photo only; the global rule on the rest; a None
  answer on three photos is ONE reply row, not three;
* old stored records (`photo_placement: "overlay"` with no `photo_own_ids`) read as before.
"""

from __future__ import annotations

from types import SimpleNamespace

from app.kria.brief import BriefRequirement, BriefUpdate, CreativeBrief, apply_updates
from app.kria.photo_placement import (
    PhotoUse,
    own_photo_placements,
    photo_placement_of,
    resolve_photo_uses,
)
from app.pipeline.unified_montage import BriefView, UnifiedClip, brief_view, plan_unified_montage

PHOTOS = ["asset-aaaa1111-photo", "asset-bbbb2222-photo", "asset-cccc3333-photo"]
ROW = [p.removeprefix("asset-") for p in PHOTOS]


def _req(rid: str, scope: str, placement: str, text: str = "x") -> BriefRequirement:
    return BriefRequirement(
        id=rid,
        kind="style",
        scope=scope,
        description=text,
        facts={"photo_placement": placement},
    )


def _brief(*reqs: BriefRequirement) -> CreativeBrief:
    return CreativeBrief(version=1, requirements=list(reqs))


def _update(scope: str, placement: str, text: str = "Photo placement") -> BriefUpdate:
    return BriefUpdate(
        operation="add",
        kind="style",
        scope=scope,
        description=text,
        facts={"photo_placement": placement},
    )


def _live(brief: CreativeBrief) -> dict[str, str]:
    return {req.id: f"{req.scope}={req.facts['photo_placement']}" for req in brief.live()}


# --------------------------------------------------------------------- resolver


def test_a_photos_own_rule_outranks_the_global_rule_which_outranks_full_screen():
    brief = _brief(_req("g", "global", "overlay"), _req("p", f"clip:{PHOTOS[1]}", "sequence"))
    uses = {use.media_id: use.placement for use in resolve_photo_uses(brief, PHOTOS)}
    assert uses == {PHOTOS[0]: "overlay", PHOTOS[1]: "sequence", PHOTOS[2]: "overlay"}
    assert {u.placement for u in resolve_photo_uses(None, PHOTOS)} == {"sequence"}
    assert {u.placement for u in resolve_photo_uses(_brief(), PHOTOS)} == {"sequence"}


def test_the_scope_forms_of_one_photo_are_one_photo_and_an_unknown_scope_decides_nothing():
    for scope in (f"clip:{PHOTOS[0]}", "clip:aaaa1111-photo"):
        uses = resolve_photo_uses(_brief(_req("p", scope, "overlay")), PHOTOS)
        assert [u.placement for u in uses] == ["overlay", "sequence", "sequence"]
    stranger = _brief(_req("p", "clip:asset-zzzz9999-photo", "overlay"))
    assert {u.placement for u in resolve_photo_uses(stranger, PHOTOS)} == {"sequence"}
    # "photo" is a tail of all three ids: ambiguous, so it names none of them.
    ambiguous = _brief(_req("p", "clip:photo", "overlay"))
    assert {u.placement for u in resolve_photo_uses(ambiguous, PHOTOS)} == {"sequence"}


def test_the_latest_rule_for_a_photo_wins_and_a_superseded_one_does_not_count():
    old = _req("p1", f"clip:{PHOTOS[0]}", "overlay")
    new = _req("p2", f"clip:{PHOTOS[0]}", "sequence")
    dead = _req("p3", f"clip:{PHOTOS[1]}", "overlay").model_copy(update={"status": "superseded"})
    uses = resolve_photo_uses(_brief(old, new, dead), PHOTOS)
    assert [u.placement for u in uses] == ["sequence"] * 3


def test_order_follows_the_creators_picked_footage_order():
    uses = resolve_photo_uses(None, PHOTOS, footage_order=[PHOTOS[2], "clip", PHOTOS[0]])
    assert [u.media_id for u in uses] == [PHOTOS[2], PHOTOS[0], PHOTOS[1]]
    assert uses[0] == PhotoUse(PHOTOS[2], "sequence", 0)


def test_the_global_reader_still_sees_only_the_global_rule():
    brief = _brief(_req("p", f"clip:{PHOTOS[0]}", "overlay"))
    assert photo_placement_of(brief) is None
    assert own_photo_placements(brief.live(), PHOTOS) == {PHOTOS[0]: "overlay"}


# ----------------------------------------------------------------- supersession


def test_a_new_rule_for_one_photo_leaves_the_others_standing():
    first = apply_updates(
        None, [_update(f"clip:{p}", "sequence") for p in PHOTOS], source_turn_id="1"
    )
    second = apply_updates(
        first, [_update(f"clip:{PHOTOS[1]}", "overlay")], source_turn_id="2", creator_text="x"
    )
    uses = {u.media_id: u.placement for u in resolve_photo_uses(second, PHOTOS)}
    assert uses == {PHOTOS[0]: "sequence", PHOTOS[1]: "overlay", PHOTOS[2]: "sequence"}
    assert len(second.live()) == 3


def test_a_later_global_rule_retires_every_per_photo_rule():
    first = apply_updates(
        None, [_update(f"clip:{p}", "sequence") for p in PHOTOS], source_turn_id="1"
    )
    second = apply_updates(
        first, [_update("global", "overlay", "Photos on top")], source_turn_id="2"
    )
    assert {u.placement for u in resolve_photo_uses(second, PHOTOS)} == {"overlay"}
    assert [req.scope for req in second.live()] == ["global"]


def test_a_per_photo_rule_does_not_retire_the_global_rule():
    first = apply_updates(None, [_update("global", "overlay")], source_turn_id="1")
    second = apply_updates(first, [_update(f"clip:{PHOTOS[0]}", "sequence")], source_turn_id="2")
    assert photo_placement_of(second) == "overlay"
    uses = {u.media_id: u.placement for u in resolve_photo_uses(second, PHOTOS)}
    assert uses == {PHOTOS[0]: "sequence", PHOTOS[1]: "overlay", PHOTOS[2]: "overlay"}


def test_a_typed_clips_only_ask_retires_per_photo_rules_too():
    first = apply_updates(
        None, [_update(f"clip:{p}", "overlay") for p in PHOTOS], source_turn_id="1"
    )
    clips_only = BriefUpdate(
        operation="add",
        kind="select",
        scope="global",
        description="Use only video clips, no photos",
        facts={"only_media_kind": "video"},
    )
    second = apply_updates(first, [clips_only], source_turn_id="2")
    assert [req.kind for req in second.live()] == ["select"]


def test_where_a_photo_goes_is_not_a_request_to_show_it():
    from app.kria.brief import requested_media

    brief = _brief(_req("p", f"clip:{PHOTOS[0]}", "sequence", "Photo plays full screen"))
    assert requested_media(brief, PHOTOS) == {}


# ----------------------------------------------------------------------- writer


def _video(i: int) -> UnifiedClip:
    return UnifiedClip(
        media_id=f"c{i}",
        proxy_path=f"users/u/analysis-proxy-c{i}.mp4",
        generation="1",
        duration_s=5.0,
        width=1920,
        height=1080,
    )


def _photo(i: int) -> UnifiedClip:
    return UnifiedClip(
        media_id=ROW[i],
        manifest_id=PHOTOS[i],
        proxy_path=f"users/u/plan/pool/{i}.jpg",
        generation=str(40 + i),
        duration_s=0,
        lane="asset",
        kind="image",
    )


def _plan(brief: CreativeBrief | None, photos: int = 3):
    return plan_unified_montage(
        [_video(0), _video(1)],
        brief_view(brief),
        visuals=[_photo(i) for i in range(photos)],
    )


def _stills(plan) -> list[str]:
    return [media_id for media_id in plan.clip_ids if media_id in ROW]


def test_photo_two_on_top_gives_one_card_and_two_stills():
    brief = _brief(
        _req("a", f"clip:{PHOTOS[0]}", "sequence", "Photos full screen"),
        _req("b", f"clip:{PHOTOS[1]}", "overlay", "Photos on top"),
        _req("c", f"clip:{PHOTOS[2]}", "sequence", "Photos full screen"),
    )
    plan = _plan(brief)
    record = plan.record()
    assert [pin["media_id"] for pin in record["photo_overlay_pins"]] == [ROW[1]]
    assert record["photo_overlay_ids"] == [PHOTOS[1]]
    assert record["photo_placement"] == "overlay"
    assert record["photo_placement_photo_ids"] == PHOTOS
    assert sorted(record["photo_own_ids"]) == sorted(PHOTOS)
    assert _stills(plan) == [ROW[0], ROW[2]]


def test_none_answer_keeps_all_three_photos_full_screen_and_asks_for_no_overlay_lane():
    brief = _brief(*(_req(f"s{i}", f"clip:{p}", "sequence") for i, p in enumerate(PHOTOS)))
    plan = _plan(brief)
    record = plan.record()
    assert record["photo_overlay_ids"] == [] and record["photo_overlay_pins"] == []
    assert record["photo_placement"] == "sequence"
    assert sorted(_stills(plan)) == sorted(ROW)


def test_a_global_overlay_rule_with_one_photo_overridden_keeps_that_one_full_screen():
    brief = _brief(_req("g", "global", "overlay"), _req("p", f"clip:{PHOTOS[1]}", "sequence"))
    plan = _plan(brief)
    assert plan.record()["photo_overlay_ids"] == [PHOTOS[0], PHOTOS[2]]
    assert _stills(plan) == [ROW[1]]


def test_every_photo_overridden_to_full_screen_under_a_global_overlay_rule_has_no_cards():
    brief = _brief(
        _req("g", "global", "overlay"),
        *(_req(f"s{i}", f"clip:{p}", "sequence") for i, p in enumerate(PHOTOS)),
    )
    record = _plan(brief).record()
    assert record["photo_overlay_ids"] == []
    assert record["photo_placement"] == "sequence"


def test_a_global_rule_alone_is_unchanged_and_names_no_own_photos():
    record = plan_unified_montage(
        [_video(0), _video(1)], BriefView(photo_placement="overlay"), visuals=[_photo(0)]
    ).record()
    assert record["photo_placement"] == "overlay"
    assert "photo_own_ids" not in record
    assert record["photo_overlay_ids"] == [PHOTOS[0]]


def test_no_rule_at_all_records_nothing():
    assert "photo_placement" not in _plan(None).record()


# ---------------------------------------------------------------------- readers


def _manifest() -> SimpleNamespace:
    return SimpleNamespace(media=[SimpleNamespace(media_id=p, kind="image") for p in PHOTOS])


def test_the_length_budget_counts_only_the_full_screen_photos():
    from app.kria.planner import _held_visual_pool

    strategy = {"edit_format": "montage"}
    brief = _brief(_req("b", f"clip:{PHOTOS[1]}", "overlay"))
    assert _held_visual_pool(_manifest(), strategy, brief) == (PHOTOS[0], PHOTOS[2])
    assert _held_visual_pool(_manifest(), strategy, _brief(_req("g", "global", "overlay"))) == ()
    assert _held_visual_pool(_manifest(), strategy, None) == tuple(PHOTOS)


def test_the_plan_card_leaves_out_only_the_photos_that_became_cards():
    from app.services.creator_render_contract import _edit_visuals

    snapshot = {"visuals": [{"media_id": p, "kind": "image"} for p in PHOTOS]}
    brief = _brief(_req("b", f"clip:{PHOTOS[1]}", "overlay"))
    shown = [
        row["media_id"] for row in _edit_visuals(snapshot, {"edit_format": "montage"}, brief=brief)
    ]
    assert shown == [PHOTOS[0], PHOTOS[2]]


def test_the_preflight_judges_the_photos_on_top_not_every_photo(monkeypatch):
    import app.services.phone_rollout as rollout
    from app.services.phone_montage_preflight import _photo_overlay_preflight_problem

    monkeypatch.setattr(rollout, "phone_timed_cards_supported", lambda: True)
    brief = _brief(_req("b", f"clip:{PHOTOS[1]}", "overlay"))
    plan = _plan(brief)
    snapshot = {"visuals": [{"media_id": p, "kind": "image"} for p in PHOTOS]}
    assert (
        _photo_overlay_preflight_problem(plan, {"edit_format": "montage"}, snapshot, brief) is None
    )


# --------------------------------------------------------------------- receipts


def _facts(record: dict, rendered: dict | None = None):
    from app.kria.brief_checks import plan_facts_from_unified_montage

    return plan_facts_from_unified_montage(record)


def test_receipts_judge_each_photo_on_its_own_rule_and_the_global_rule_on_the_rest():
    from app.kria.brief_checks import build_receipts

    brief = _brief(
        _req("g", "global", "sequence", "Photos full screen"),
        _req("b", f"clip:{PHOTOS[1]}", "overlay", "Photos on top"),
    )
    record = _plan(brief).record()
    receipts = {r.requirement_id: r for r in build_receipts(brief.live(), _facts(record))}
    # The photos play in the plan as the rules say: nothing is partial.
    assert all(r.status == "met" for r in receipts.values()), receipts


def test_a_none_answer_on_three_photos_is_one_reply_row():
    from app.kria.brief_checks import build_receipts, reply_from_receipts

    updates = [_update(f"clip:{p}", "sequence", "Photos full screen") for p in PHOTOS]
    brief = apply_updates(None, updates, source_turn_id="7")
    record = _plan(brief).record()
    receipts = build_receipts(brief.live(), _facts(record), include_unchecked=True)
    reply = reply_from_receipts(brief, receipts)
    assert reply.count("Photos full screen") == 1, reply


def test_an_old_stored_record_without_own_ids_reads_as_before():
    from app.kria.brief_checks import check_requirement

    req = _req("g", "global", "overlay", "Photos on top")
    record = {
        "clip_ids": ["video"],
        "photo_placement": "overlay",
        "photo_placement_photo_ids": [PHOTOS[0]],
        "photo_overlay_ids": [PHOTOS[0]],
    }
    assert check_requirement(req, _facts(record)).status in {"met", "partial"}
