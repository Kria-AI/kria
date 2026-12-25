"""Editor ops v2, one part of a generated moment (KRI-1819).

``patch_group_child {group_id, child_id, patch}`` changes only the layer it names. The same op
serves the phone's inspector (`app.services.effect_group_inspector`), and its one handler is
`app.services.effect_group_edits.patch_child`. Offered to chat only where
``app.kria.effect_group_chat.view`` opened the family and wrote ``snapshot["effect_groups"]``.
"""

from __future__ import annotations

from typing import Any

from app.agents.editor_ops_v2 import OpSpec

FAMILY = "effect_group"


def _part(snapshot: Any, group_id: object, child_id: object) -> dict[str, Any] | None:
    section = snapshot.get("effect_groups") if isinstance(snapshot, dict) else None
    for group in section or []:
        if group["group_id"] == group_id:
            return next((c for c in group["children"] if c["child_id"] == child_id), None)
    return None


def _coerce_patch(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    from app.services.effect_group_edits import NEW_TAKE, refusal  # noqa: PLC0415

    part, patch = _part(snapshot, payload.get("group_id"), payload.get("child_id")), None
    if isinstance(payload.get("patch"), dict):
        patch = payload["patch"]
    if part is None or not patch:
        state.invalid_value()
        return None
    # The server's own sentence, because the way on is in the app and not in another try.
    if any(part["fields"].get(key, {}).get("edit") == NEW_TAKE for key in patch):
        code = "effect_group_needs_new_take"
    elif any(part["fields"].get(key, {}).get("edit") != "local" for key in patch):
        code = "effect_group_field_unavailable"
    else:
        return {"group_id": payload["group_id"], "child_id": payload["child_id"], "patch": patch}
    state.reply_notes.append(refusal(code))
    state.reject(op=name, reason="capability_unavailable", detail=refusal(code))
    return None


SPECS: list[OpSpec] = [
    OpSpec(
        name="patch_group_child",
        required=frozenset({"group_id", "child_id", "patch"}),
        family=frozenset({FAMILY}),
        coerce=_coerce_patch,
    ),
]


def register_handlers() -> None:
    from app.services import kria_editor_ops  # noqa: PLC0415
    from app.services.effect_group_edits import patch_child  # noqa: PLC0415

    kria_editor_ops.register_handler("patch_group_child", patch_child)
