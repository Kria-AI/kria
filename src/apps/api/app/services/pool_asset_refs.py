"""Pure durable-reference checks shared by pool deletion and maintenance GC."""

from __future__ import annotations

from typing import Any

from app.services.effect_groups import KEY as EFFECT_GROUPS
from app.services.effect_groups import shows_asset

# The keys a job's plan names a stored source under: an overlay card (`src_gcs_path`), a pinned
# phone visual (`gcs_path`), and the rest. Pending `overlay_suggestions` are dismissible, so they
# never hold a file.
_SOURCE_PATH_KEYS = ("gcs_path", "src_gcs_path", "source_gcs_path", "raw_storage_path")
_PENDING_KEY = "overlay_suggestions"


def item_references_pool_path(item: Any, gcs_path: str) -> bool:
    if gcs_path in {path for path in (item.clip_gcs_paths or []) if isinstance(path, str)}:
        return True
    return any(
        isinstance(assignment, dict) and assignment.get("gcs_path") == gcs_path
        for assignment in (item.clip_assignments or [])
    )


def names_pool_asset(
    value: object, *, asset_id: str, gcs_path: str, skip_removed: bool = False
) -> bool:
    """Whether an edit (a job's plan, a draft's payload) names the Visual, ignoring dismissible
    pending suggestions. ``skip_removed`` also ignores the rows a lane keeps after they were
    taken out."""
    visual = {"asset_id": asset_id, "gcs_path": gcs_path, "skip_removed": skip_removed}
    if isinstance(value, list):
        return any(names_pool_asset(entry, **visual) for entry in value)
    if not isinstance(value, dict):
        return False
    if skip_removed and value.get("removed") is True:
        return False
    if str(value.get("asset_id") or "") == asset_id:
        return True
    if any(value.get(key) == gcs_path for key in _SOURCE_PATH_KEYS):
        return True
    return any(
        shows_asset(child or [], asset_id)
        if key == EFFECT_GROUPS
        else key != _PENDING_KEY and names_pool_asset(child, **visual)
        for key, child in value.items()
    )


def job_references_pool_asset(job: Any, *, asset_id: str, gcs_path: str) -> bool:
    """Find render inputs while ignoring dismissible pending suggestions."""
    if getattr(job, "raw_storage_path", None) == gcs_path:
        return True
    return names_pool_asset(job.assembly_plan or {}, asset_id=asset_id, gcs_path=gcs_path)


def plan_source_paths(plan: object) -> set[str]:
    """Every stored source a job's plan renders from, by the rule above (KRI-1866)."""
    found: set[str] = set()

    def _walk(node: object) -> None:
        if isinstance(node, list):
            for child in node:
                _walk(child)
            return
        if not isinstance(node, dict):
            return
        found.update(path for key in _SOURCE_PATH_KEYS if isinstance(path := node.get(key), str))
        for key, child in node.items():
            if key != _PENDING_KEY:
                _walk(child)

    _walk(plan)
    return found


def pool_paths_in_payload(value: object, *, prefix: str) -> set[str]:
    """Collect pool source paths from untrusted overlay/suggestion payloads."""
    found: set[str] = set()

    def _walk(node: object) -> None:
        if isinstance(node, list):
            for child in node:
                _walk(child)
            return
        if not isinstance(node, dict):
            return
        for key in ("gcs_path", "src_gcs_path", "source_gcs_path"):
            path = node.get(key)
            if isinstance(path, str) and path.startswith(prefix):
                found.add(path)
        for child in node.values():
            _walk(child)

    _walk(value)
    return found
