"""Every reader of the Visuals pool says whether it skips a generated scene (KRI-1727). Guard.

A scene (``analysis.source == "generated_scene"``, KRI-1706) is a ready video in the creator's
Visuals, made for one passage of one edit. It shows only where it is placed: a scene card, a
scene segment or a Montage scene clip. So a reader that picks Visuals on its own, offers them to
a model, or mirrors one that does, skips it; a reader that resolves a row the creator, a Save or
an approved edit already named, or that keeps the pool's books (uploads, the 100-row cap,
deletion, retention), accepts it like any other row.

Failure list (written before the code):

  G1  a new function that selects ``PlanItemAsset`` rows lands without a decision: a scene
      silently becomes an ordinary video there. Every reader the scan finds must be listed.
  G2  a reader listed as skipping does not filter: the listing is a claim, so its function (or
      the one named as filtering for it) must call the scene test.
  G3  a listed reader is renamed or removed: the stale entry hides that the decision moved.
  G4  a mirror skips while its original does not (or the reverse), so two digests or counts of
      one pool disagree: mirrors are listed next to what they mirror, both skipping.

Behaviour, not just the listing: ``tests/services/test_scene_readers_kri1727.py``.
The scan covers ORM selects and counts of ``PlanItemAsset``; ``db.get`` by id and the raw
``EXISTS`` in ``temporary_uploads`` resolve or keep the books, so they would accept anyway.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import cache
from pathlib import Path

API = Path(__file__).resolve().parents[1]
SCENE_FILTERS = {"not_a_scene", "without_scenes", "is_generated_scene"}


@dataclass(frozen=True)
class Skips:
    why: str
    filtered_in: str | None = None  # the function that filters, when not the reader itself


@dataclass(frozen=True)
class Accepts:
    why: str


BY_ID = "resolves rows already named by id or path"
BOOKS = "keeps the pool's books"
MANIFEST = "the chat manifest's rows, so a planner never names a scene"

READERS: dict[str, Skips | Accepts] = {
    # ── the chat manifest and its mirrors (strategy cards, ending clip, background, beats) ──
    "app/services/creator_sessions.py::resolve_item_creator_context": Skips(MANIFEST),
    "app/services/creator_sessions.py::creator_media_truncation_notice": Skips(MANIFEST),
    "app/services/creator_sessions.py::load_intent_clips_for_item": Skips(MANIFEST),
    "app/services/creator_preparation.py::asset_query": Skips(MANIFEST),
    "app/kria/planner.py::_snapshot_visual_rows": Skips(MANIFEST),
    # The clip-order card lists the Visuals the manifest lists (story parts).
    "app/services/story_parts.py::_pool_query": Skips(MANIFEST),
    "app/services/phone_destination.py::_pool_kinds_query": Skips(MANIFEST),
    # ── unified montage: the worker, its preflight and its dispatch gates ──
    "app/tasks/generative_build.py::ready_visual_rows": Skips("unified montage pool"),
    "app/tasks/content_plan_build.py::_edit_asset_rows": Skips("mirrors the montage pool"),
    "app/tasks/content_plan_build.py::_dispatch_item_render": Skips(
        "a scene is no Visual a clip-only montage would drop"
    ),
    "app/routes/creation_threads.py::_device_ready_visual_count": Skips(
        "Visuals a post can be built from"
    ),
    # ── guided story pool and the direction digest that must agree with it ──
    "app/tasks/edit_proposal_build.py::_pool_refs": Skips("guided story pool"),
    "app/routes/plan_items.py::_current_direction_media_refs": Skips("mirrors `_pool_refs`"),
    "app/routes/plan_items.py::_edit_guide_media_summary": Skips("the edit guide's media"),
    "app/routes/plan_items.py::_maybe_auto_design_generate": Skips("mirrors `_pool_refs`"),
    "app/routes/plan_items.py::edit_proposal_conversation_turn": Skips("mirrors `_pool_refs`"),
    "app/routes/plan_items.py::draft_item_edit_proposal": Skips("mirrors `_pool_refs`"),
    "app/tasks/edit_proposal_build.py::_dispatch_after_auto_design": Skips(
        "a scene is no Visual a clip-only montage would drop"
    ),
    # ── matchers and planners that place Visuals on their own ──
    "app/kria/planner.py::_background_pool_rows": Skips("chat's set_background pool"),
    "app/services/phone_overlay_grounding.py::_load_ready_pool_assets": Skips(
        "Talking transcript matcher (KRI-1706)", filtered_in="ground_phone_subtitled_overlays"
    ),
    "app/tasks/autoplace.py::match_overlay_suggestions": Skips("cloud overlay matcher"),
    "app/tasks/generative_build.py::_maybe_autoplace_after_finalize": Skips(
        "the matcher's precheck"
    ),
    "app/routes/plan_items.py::suggest_overlays": Skips("the matcher's precheck"),
    "app/tasks/autoplace.py::plan_visual_blocks": Skips("visual-block planner"),
    "app/tasks/autoplace.py::analyze_pool_asset": Skips(
        "whether a Slides photo sits beside the creator's own video; a scene is not hers"
    ),
    "app/tasks/autoplace.py::_materialize_extracted_frames": Skips(
        "counts the Visuals the block planner can use"
    ),
    "app/tasks/generative_build.py::_load_smart_caption_assets": Skips("Smart Captions"),
    "app/services/scene_set_backend.py::_clips": Skips("scene ideas read her footage"),
    "app/routes/plan_items.py::_owned_ready_slide_assets": Skips(
        "slides from all her Visuals; one she picks by id is hers"
    ),
    "app/services/creator_editorial_taste.py::capture_project": Skips(
        "Kria's scene titles are not her taste"
    ),
    "app/services/visual_library_placement.py::library_plan": Skips(
        "KRI-1754 placement agent puts library picks on words; a scene plays only as its card"
    ),
    "app/kria/cutaway_chat.py::check": Skips(
        "chat prefers her own footage over a generated clip; a scene is not hers"
    ),
    # ── by id: the creator's pick, a Save, an approved edit or snapshot ──
    "app/kria/order_replacement_sources.py::_visual_query": Accepts(BY_ID),
    "app/kria/prepared_execution.py::_slide_query": Accepts(BY_ID),
    "app/services/cut_effects.py::_take_rows": Accepts(BY_ID),
    "app/services/cut_effects.py::_Edit._visual_assets": Accepts(
        "the rows a Save resolves its visual blocks against, as in `_editor_commit_item`"
    ),
    "app/kria/prepared_execution.py::_source_queries": Accepts(BY_ID),
    "app/routes/creation_threads.py::set_speaker_background": Accepts(BY_ID),
    "app/routes/creator_agent.py::_resolve_creator_overlay_asset": Accepts(BY_ID),
    "app/routes/generative_jobs.py::guided_timeline_image_preview_paths": Accepts(BY_ID),
    "app/routes/plan_items.py::attach_clips": Accepts(BY_ID),
    "app/routes/plan_items.py::_proposal_media_is_current": Accepts(BY_ID),
    "app/routes/plan_items.py::_validate_slide_stickers": Accepts(BY_ID),
    "app/routes/plan_items.py::_require_ready_pool_paths": Accepts(BY_ID),
    "app/routes/plan_items.py::_require_verified_pool_paths": Accepts(BY_ID),
    "app/routes/plan_items.py::_editor_commit_item": Accepts(BY_ID),
    "app/routes/plan_items.py::retime_visual_block": Accepts(BY_ID),
    "app/routes/plan_items.py::reanalyze_pool_asset": Accepts(
        "by id; a ready row only gets its poster again, never paid analysis"
    ),
    "app/routes/plan_items.py::update_pool_asset_context": Accepts(BY_ID),
    "app/services/scene_photos.py::_stored": Accepts(
        "finds the photo this module stored under its own key, to reuse it"
    ),
    "app/services/creation_editor_actions.py::execute_visual_removal": Accepts(BY_ID),
    "app/services/creation_editor_actions.py::execute_copilot_edit": Accepts(BY_ID),
    "app/services/edit_proposals.py::validate_approved_proposal_media_sync": Accepts(BY_ID),
    "app/services/phone_speaker_background.py::_scoped_row_query": Accepts(BY_ID),
    "app/services/phone_overlay_grounding.py::_load_processing_pool_assets": Accepts(
        "KRI-1758 background wait: only rows the request names, still processing; "
        "a scene is admitted already ready"
    ),
    "app/services/phone_visuals.py::bind_phone_visual_assets": Accepts(BY_ID),
    "app/services/staged_visual_preview.py::staged_visual_native_assets": Accepts(BY_ID),
    "app/services/slide_post_generation_receipts.py::capture_inputs": Accepts(BY_ID),
    "app/tasks/generative_build.py::_resolve_slide_post_draft_and_assets": Accepts(BY_ID),
    "app/tasks/generative_build.py::_motion_asset_identities": Accepts(BY_ID),
    "app/tasks/generative_build.py::_rerender_guided_story_revision": Accepts(BY_ID),
    "app/services/effect_group_takes.py::admitted_groups": Accepts(BY_ID),
    "app/services/generated_overlay_pool.py::_statement": Accepts(
        "the generated pool offers a scene to place on purpose"
    ),
    "app/kria/planner.py::_attach_visual_variations": Accepts(
        "KRI-1754 chat library: a scene is labelled a scene, offered only where one can be placed; "
        "a cutaway's take is left out (KRI-1817)"
    ),
    # ── the scenes themselves, for a new version of their video (KRI-1864) ──
    "app/services/carried_scenes.py::_made_for": Accepts("reads the scenes, and nothing else"),
    "app/services/carried_scenes.py::_without_deleted": Accepts(BY_ID),
    # ── a scene is a video: readers of images only never see one ──
    "app/services/intro_card_pool.py::_statement": Accepts("images only"),
    "app/services/overlay_generation.py::generate_overlay_plan": Accepts("images only"),
    "app/services/scene_pictures.py::_owned_images": Accepts("images only"),
    # ── the pool's books: lists, uploads, the cap, lineage, deletion, retention, admin ──
    "app/routes/plan_items.py::list_pool_assets": Accepts("her Visuals grid shows the scene"),
    "app/routes/plan_items.py::get_slide_post_state": Accepts("lists her Visuals to pick from"),
    "app/routes/plan_items.py::create_pool_upload_urls": Accepts(BOOKS),
    "app/routes/plan_items.py::register_pool_asset": Accepts(BOOKS),
    "app/routes/plan_items.py::upload_pool_asset": Accepts(BOOKS),
    "app/routes/plan_items.py::delete_pool_asset": Accepts(BOOKS),
    "app/routes/creation_threads.py::_response": Accepts("a scene takes a place of the cap"),
    "app/routes/creation_threads.py::delete_thread": Accepts(BOOKS),
    "app/routes/me.py::confirm_account_deletion": Accepts(BOOKS),
    "app/services/visual_pool_capacity.py::occupied_sync": Accepts(
        "a scene takes a place of the cap"
    ),
    "app/services/media_library_projections.py::project_library_visual": Accepts(BOOKS),
    "app/services/media_library_capture.py::_from_posts": Accepts(BY_ID),
    "app/services/pool_analysis_deadline.py::queue_backlog_stmt": Accepts(BOOKS),
    "app/services/slide_post_ai_authority.py::authority_snapshot": Accepts(
        "the lineage of every row"
    ),
    "app/tasks/edit_proposal_build.py::_run_draft_attempt": Accepts(
        "ownership and status of every row"
    ),
    "app/tasks/maintenance.py::reconcile_stale_pool_assets": Accepts(BOOKS),
    "app/tasks/storage_retention.py::_protected_references": Accepts(BOOKS),
    "app/tasks/storage_retention.py::_entry_is_protected": Accepts(BOOKS),
    "app/routes/admin_plan_items.py::get_plan_item_debug": Accepts("admin"),
    "app/routes/admin_plan_items.py::put_plan_item_phone_lanes": Accepts("admin"),
}


def _reads_pool(call: ast.Call) -> bool:
    func = call.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    if not call.args:
        return False
    first = ast.unparse(call.args[0])
    if name in {"select", "_select", "query"}:
        return first == "PlanItemAsset" or first.startswith("PlanItemAsset.")
    return name == "select_from" and first == "PlanItemAsset"


@cache
def _scan() -> tuple[frozenset[str], frozenset[str]]:
    """The functions under ``app/`` that call the scene test, and the ones that read the pool
    themselves (a nested function is its own reader), as ``path::name`` (a method ``Class.name``).

    Only files that spell ``PlanItemAsset`` are parsed: a reader has to name it, and a reader's
    filter is in the reader's file. Only names are kept: the trees of all of ``app/`` made every
    garbage collection in the worker take seconds."""
    filtering: set[str] = set()
    readers: set[str] = set()
    for path in sorted((API / "app").rglob("*.py")):
        if "migrations" in path.parts:
            continue
        source = path.read_text()
        if "PlanItemAsset" not in source:
            continue
        relative = path.relative_to(API).as_posix()

        def visit(node: ast.AST, stack: list[str], owner: str | None, relative: str) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.ClassDef):
                    visit(child, [*stack, child.name], owner, relative)
                elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    name = [*stack, child.name]
                    key = f"{relative}::{'.'.join(name)}"
                    if _calls_scene_filter(child):
                        filtering.add(key)
                    visit(child, name, key, relative)
                else:
                    if owner and isinstance(child, ast.Call) and _reads_pool(child):
                        readers.add(owner)
                    visit(child, stack, owner, relative)

        visit(ast.parse(source), [], None, relative)
    return frozenset(filtering), frozenset(readers)


def _calls_scene_filter(node: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Call)
        and (getattr(n.func, "id", None) or getattr(n.func, "attr", None)) in SCENE_FILTERS
        for n in ast.walk(node)
    )


def test_g1_every_pool_reader_has_a_decision() -> None:
    missing = sorted(_scan()[1] - set(READERS))
    assert not missing, (
        "New Visuals-pool readers: decide whether each skips a generated scene "
        "(`generated_scenes.not_a_scene`) and list it in READERS:\n" + "\n".join(missing)
    )


def test_g2_every_skipping_reader_filters() -> None:
    filters = _scan()[0]
    unfiltered = []
    for key, decision in READERS.items():
        if not isinstance(decision, Skips):
            continue
        path = key.split("::")[0]
        filtering = f"{path}::{decision.filtered_in}" if decision.filtered_in else key
        if filtering not in filters:
            unfiltered.append(filtering)
    assert not unfiltered, "Listed as skipping a scene but never filters:\n" + "\n".join(unfiltered)


def test_g3_no_listed_reader_is_stale() -> None:
    stale = sorted(set(READERS) - _scan()[1])
    assert not stale, "No longer read the pool (rename or drop the entry):\n" + "\n".join(stale)


def test_g4_the_scan_sees_a_reader_it_must_not_miss() -> None:
    """The negative control: the scan finds known shapes (a select, a count, a nested query)."""
    readers = _scan()[1]
    for known in (
        "app/kria/planner.py::_background_pool_rows",  # select(PlanItemAsset)
        "app/services/visual_pool_capacity.py::occupied_sync",  # select_from(PlanItemAsset)
        "app/kria/prepared_execution.py::_slide_query",  # select(PlanItemAsset.id, ...)
    ):
        assert known in readers, known
