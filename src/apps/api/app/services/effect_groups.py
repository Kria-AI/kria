"""Generated moments as saved groups: where the records live and what keeps them true (KRI-1817).

A group names rows of the editor's lanes. **The row wins and the record follows**: whatever the
record repeats from a row is read back from it each time a draft or a Save is stored (`settled`).
So an old build, chat and Undo edit rows as they always have. docs/pipelines/video-groups.md has the
shape and why. Nothing here reads the database; the takes and a client's own lists are in
`effect_group_takes.py`.

No key is written for an edit that never had a group, so older projects are stored byte for byte.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterator
from typing import Any

from app.schemas.effect_group import FOOTAGE_VERSION, LOOP_VERSION, MAX_SECONDS, VERSION

KEY = "effect_groups"
_TAKE_FOLDER = re.compile(r"/pool/([0-9a-f-]{36})/")

Group = dict[str, Any]
Rows = Callable[[str], list[Any] | None]


def payload_groups(payload: Any) -> list[Group] | None:
    """The groups a draft's ``editor_payload`` holds. None when it does not say, so the saved
    video's stand: only a payload with ``sections`` is the whole edit."""
    if not isinstance(payload, dict):
        return None
    sections = payload.get("sections")
    if isinstance(sections, dict):
        return list(sections.get(KEY) or [])
    return list(payload[KEY] or []) if KEY in payload else None


def standing(payload: Any, variant: dict[str, Any] | None) -> list[Group]:
    """The groups of the edit whose draft is ``payload``, over its saved ``variant``."""
    groups = payload_groups(payload)
    return groups if groups is not None else list((variant or {}).get(KEY) or [])


def with_groups(
    payload: dict[str, Any], groups: list[Group], variant: dict[str, Any] | None = None
) -> dict[str, Any]:
    """``payload`` holding exactly ``groups``. No key is added for none, except where leaving it
    out would mean those of the saved ``variant``."""
    sections = payload.get("sections")
    if isinstance(sections, dict):
        return {**_without(payload), "sections": {**_without(sections), **_key(groups)}}
    if not groups and (variant or {}).get(KEY):
        return {**payload, KEY: []}
    return {**_without(payload), **_key(groups)}


def _without(home: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in home.items() if key != KEY}


def _key(groups: list[Group]) -> dict[str, Any]:
    return {KEY: groups} if groups else {}


def carried(payload: dict[str, Any], head_payload: Any, variant: dict[str, Any]) -> dict[str, Any]:
    """A chat draft written from the phone's own lanes, which never name groups, with those of the
    draft it replaces."""
    groups = payload_groups(head_payload)
    if groups is None or payload_groups(payload) is not None:
        return payload
    return with_groups(payload, groups, variant)


def settled_payload(payload: dict[str, Any]) -> dict[str, Any]:
    groups = payload_groups(payload)
    if not groups:
        return payload
    return with_groups(payload, settled(groups, _payload_rows(payload)))


def _payload_rows(payload: dict[str, Any]) -> Rows:
    """A draft chat wrote holds a lane flat and in `sections`. The flat one is the edit, as it is in
    `project_editor_draft` and on the phone."""
    sections = payload.get("sections")
    nested = sections if isinstance(sections, dict) else {}
    return lambda lane: payload[lane] if payload.get(lane) is not None else nested.get(lane)


def whole_edit(payload: dict[str, Any]) -> dict[str, Any]:
    """A draft that holds moments, every lane flat, as `project_editor_draft` reads it: the phone
    stores a lane in ``sections`` alone. Any other draft as it is."""
    sections = payload.get("sections")
    if not payload_groups(payload) or not isinstance(sections, dict):
        return payload
    return {**sections, **{key: value for key, value in payload.items() if value is not None}}


def put_on_variant(job: Any, variant_id: str, groups: list[Group]) -> None:
    """The Save's groups, on the video it saved. A group whose rows are all gone goes with them."""
    plan = dict(job.assembly_plan or {})
    variants = list(plan.get("variants") or [])
    for index, variant in enumerate(variants):
        if isinstance(variant, dict) and variant.get("variant_id") == variant_id:
            break
    else:
        return
    if not groups and KEY not in variant:
        return
    rows = variant_rows(variant)
    kept = [group for group in settled(groups, rows) if _has_a_layer(group, rows)]
    variants[index] = {**_without(variant), **_key(kept)}
    job.assembly_plan = {**plan, "variants": variants}


def variant_rows(variant: dict[str, Any]) -> Rows:
    def rows(lane: str) -> list[Any] | None:
        if lane == "timeline_slots":
            if (guided := _guided_clips(variant)) is not None:
                return guided
            timeline = variant.get("user_timeline") or variant.get("ai_timeline") or {}
            return timeline.get("slots")
        return (variant.get(lane) or []) if lane in variant else None

    return rows


def _guided_clips(variant: dict[str, Any]) -> list[Any] | None:
    """A guided Montage keeps its clips in its revision, and a chat turn those of an unsaved draft
    beside it. It has no timeline of its own; one from before says nothing."""
    if (draft := variant.get("guided_draft_slots")) is not None:
        return [{**row, "asset_id": row.get("media_id")} for row in draft]
    revision = variant.get("guided_edit_revision")
    if not revision or variant.get("editor_timeline_mode") == "authored":
        return None
    return [
        {**segment, "slot_id": segment["segment_id"], "asset_id": segment["media_id"]}
        for segment in revision["segments"]
    ]


def settled(groups: list[Group], rows: Rows) -> list[Group]:
    """``groups`` with everything they repeat read back from ``rows``. A lane ``rows`` does not know
    (None) says nothing about its layers. Settling twice changes nothing."""
    return [_settled(group, rows) if known(group) else group for group in groups]


def known(group: Group) -> bool:
    """A record this server may read and change. A later version is kept as it is."""
    return group.get("version") in (VERSION, LOOP_VERSION, FOOTAGE_VERSION)


def placed(group: Group) -> str | None:
    """How a record this server knows sits in the video. None for a later version."""
    return group["placement"]["type"] if known(group) else None


def moments(groups: list[Group]) -> list[Group]:
    """The generated moments a creator edits part by part. Her own footage changed with AI is an
    ask, with its own card (docs/pipelines/visual-asks.md, row T13)."""
    return [group for group in groups if placed(group) not in (None, "footage")]


def _settled(group: Group, rows: Rows) -> Group:
    group = copy.deepcopy(group)
    for child in group["children"]:
        ref = child.get("ref")
        if ref is None or "row_id" not in ref or (lane := rows(ref["lane"])) is None:
            continue
        row = row_of(lane, ref)
        if child["role"] == "picture":
            _follow_picture(group, child, row)
        elif row is not None:
            child.pop("held", None)
            if wording := (child.get("texts") or {}).get(group.get("locale")):
                wording["text"] = str(row.get("text") or "")
                if (
                    "size_px" in wording
                    and _is_number(size := row.get("size_px"))
                    and 0 < size <= 1_000
                ):
                    wording["size_px"] = size
    return group


def _follow_picture(group: Group, child: dict[str, Any], row: dict[str, Any] | None) -> None:
    group.pop("active_take_id", None)
    if row is None:
        return
    child.pop("held", None)
    for edge in ("start_s", "end_s"):
        at = row.get(edge, row.get(f"output_{edge}"))  # a clip says when it plays, not its layer
        if _is_time(at):
            group["placement"][edge] = float(at)
    if (take := _take_shown(group, row)) is not None:
        take["state"] = "accepted"
        group["active_take_id"] = take["id"]


def _is_time(value: Any) -> bool:
    """The lane's own checks refuse a bad row. Until then the record keeps the time it had."""
    return _is_number(value) and 0 <= value <= MAX_SECONDS


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _take_shown(group: Group, row: dict[str, Any]) -> dict[str, Any] | None:
    """The group's take whose file the row shows. None is the creator's own choice of picture."""
    folder = _TAKE_FOLDER.search(str(row.get("src_gcs_path") or ""))
    for take in group.get("takes") or []:
        # The phone's clip rows name no Visual, but a generated clip's own id does.
        clip = row.get("slot_id") == f"scene-{take['asset_id']}"
        if clip or (folder and folder[1] == take["id"]) or row.get("asset_id") == take["asset_id"]:
            return take
    return None


def row_of(lane: list[Any], ref: dict[str, Any]) -> dict[str, Any] | None:
    key = "slot_id" if ref["lane"] == "timeline_slots" else "id"
    return next(
        (
            row
            for row in lane
            if isinstance(row, dict) and row.get(key) == ref["row_id"] and not row.get("removed")
        ),
        None,
    )


def _has_a_layer(group: Group, rows: Rows) -> bool:
    if not known(group) or group["placement"]["type"] == "footage":
        return True  # footage that is cut out can come back, and the change with it
    if group["placement"]["type"] in ("cut", "loop"):
        # One clip can find its neighbour again. Without both, no cut is left to come back to.
        sides = (group["placement"]["left_slot_id"], group["placement"]["right_slot_id"])
        lane = rows("timeline_slots")
        return lane is None or any(
            row_of(lane, {"lane": "timeline_slots", "row_id": side}) for side in sides
        )
    refs = [ref for child in group["children"] if "row_id" in (ref := child.get("ref") or {})]
    return any(child.get("held") for child in group["children"]) or any(
        (lane := rows(ref["lane"])) is None or row_of(lane, ref) is not None for ref in refs
    )


def picture(group: Group) -> dict[str, Any]:
    return next(child for child in group["children"] if child["role"] == "picture")


# ── The files a group keeps ─────────────────────────────────────────────────────


def _takes(edit: Any) -> Iterator[tuple[Group, dict[str, Any]]]:
    """Every accepted take in an edit (a job's plan or a draft's payload), with its group."""
    if isinstance(edit, list):
        for part in edit:
            yield from _takes(part)
    elif isinstance(edit, dict):
        for key, part in edit.items():
            if key != KEY:
                yield from _takes(part)
                continue
            for group in part or []:
                for take in group.get("takes") or []:
                    if take.get("state") == "accepted":
                        yield group, take


def take_id_in(path: str) -> str | None:
    """The paid operation whose folder ``path`` is or lies in."""
    folder = _TAKE_FOLDER.search(path)
    return folder[1] if folder else None


def take_files(edit: Any, targets: list[str]) -> set[str]:
    """The files of the edit's accepted takes inside the folders ``targets`` name: the copy that
    plays and the provider's original, which another framing is cut from."""
    folders = {
        folder[1]: target[: folder.end()]
        for target in targets
        if (folder := _TAKE_FOLDER.search(target))
    }
    files = set()
    for _, take in _takes(edit):
        if (folder := folders.get(take["id"])) is not None:
            files.add(f"{folder}{take['sha256']}.mp4")
            if original := take.get("original"):
                files.add(f"{folder}original-{original['sha256']}.mp4")
    return files


def restores_asset(edit: Any, asset_id: str) -> bool:
    return any(take.get("asset_id") == asset_id for _, take in _takes(edit))


def shows_asset(groups: list[Group], asset_id: str) -> bool:
    """Whether a group's active take is the Visual. The row that shows it, if any, says so too."""
    return any(
        take.get("id") == group.get("active_take_id") and take.get("asset_id") == asset_id
        for group in groups
        for take in group.get("takes") or []
    )
