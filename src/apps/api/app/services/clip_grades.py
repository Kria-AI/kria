"""The grade of a generated moment, put on its own clip of a finished phone recipe (KRI-1828).

The group record is the only home of a grade, so every Save reads it from there again.
docs/pipelines/clip-grade.md has the contract and the gates.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from app.kria.recipes import ClipGrade
from app.kria.recipes_v2 import EditRecipeV2
from app.services import effect_groups
from app.services.effect_groups import Group

_CLIP_OF_ROW = {
    "timeline_slots": "{}",
    "visual_blocks": "editor-media-{}",
    "media_overlays": "subtitled-overlay-{}",
}


def grades(groups: Iterable[Group]) -> dict[str, ClipGrade]:
    """Recipe clip id to grade, where a moment's colours are changed and its picture shows."""
    from app.pipeline.phone_cut_effects import clip_id  # noqa: PLC0415

    found = {}
    for group in filter(effect_groups.known, groups):
        stored = next((c["grade"] for c in group["children"] if c["role"] == "grade"), None)
        if not stored or not any(stored.values()):
            continue
        picture = effect_groups.picture(group)
        if picture.get("held") is not None:
            continue
        ref = picture.get("ref")
        if ref is None:
            found[clip_id(group["id"])] = ClipGrade(**stored)
        elif ref["lane"] in _CLIP_OF_ROW:
            found[_CLIP_OF_ROW[ref["lane"]].format(ref["row_id"])] = ClipGrade(**stored)
    return found


def _wanted(user_id: Any, variant: Mapping[str, Any]) -> dict[str, ClipGrade]:
    from app.config import settings  # noqa: PLC0415
    from app.services.phone_rollout import clip_grade_supported  # noqa: PLC0415

    if not (settings.effect_groups_for(user_id) and clip_grade_supported()):
        return {}
    return grades(variant.get(effect_groups.KEY) or [])


def with_clip_grades(
    recipe: EditRecipeV2, user_id: Any, variant: Mapping[str, Any]
) -> EditRecipeV2:
    """``recipe`` with exactly the grades of the edit's moments. An app that cannot draw one gets
    the plain colours. The same object comes back when nothing changes."""
    wanted = _wanted(user_id, variant)
    if not _differs(recipe, wanted):
        return recipe
    fields = {name: getattr(recipe, name) for name in type(recipe).model_fields}
    fields["tracks"] = [
        track.model_copy(
            update={
                "clips": [
                    clip.model_copy(update={"grade": wanted.get(clip.id)}) for clip in track.clips
                ]
            }
        )
        for track in recipe.tracks
    ]
    fields["required_capabilities"] = set(recipe.required_capabilities) - {"clipGrade"}
    return EditRecipeV2(**fields)


def changed(job: Any, variant_id: str, stored: list[Group], groups: list[Group]) -> bool:
    """The saved video's colours are not those of ``groups``, so a Save of nothing else renders."""
    from app.services.device_render import device_status  # noqa: PLC0415

    if not (grades(stored) or grades(groups)):
        return False
    try:
        status = device_status(job, variant_id)
    except KeyError:  # rendered in the cloud, which draws no grade
        return False
    if status is None or not isinstance(status.request.recipe, EditRecipeV2):
        return False
    return _differs(status.request.recipe, _wanted(job.user_id, {effect_groups.KEY: groups}))


def _differs(recipe: EditRecipeV2, wanted: Mapping[str, ClipGrade]) -> bool:
    return any(
        wanted.get(clip.id) != clip.grade
        for track in recipe.tracks
        if track.kind != "audio"
        for clip in track.clips
    )
